//go:build darwin || linux

package main

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func TestLocalSetupOnly(t *testing.T) {
	s := newSetup(testDesktop(t), "127.0.0.1:14002")
	local := "http://" + s.host
	s.state.Phase = "busy"
	for _, tc := range []struct {
		method, path, origin, key string
		want                      int
	}{
		{"GET", local + "/", "", "", 200},
		{"GET", local + "/state", "", "", 403},
		{"GET", local + "/state", "", s.key, 200},
		{"GET", "http://invalid.example/state", "", s.key, 404},
		{"GET", local + "/state?query=1", "", s.key, 404},
		{"POST", local + "/start", local, "", 403},
		{"POST", local + "/start", "http://invalid.example", s.key, 400},
		{"GET", local + "/start", local, s.key, 400},
		{"POST", local + "/start", local, s.key, 409},
	} {
		req := httptest.NewRequest(tc.method, tc.path, nil)
		req.Header.Set("Origin", tc.origin)
		req.Header.Set("Authorization", "Bearer "+tc.key)
		w := httptest.NewRecorder()
		s.ServeHTTP(w, req)
		if w.Code != tc.want || strings.Contains(w.Body.String(), s.key) || w.Header().Get("Cache-Control") != "no-store" || w.Header().Get("Access-Control-Allow-Origin") != "" {
			t.Fatal("Invalid response", tc.path, w.Code)
		}
	}
}

func TestChildSettingsAreIsolated(t *testing.T) {
	t.Setenv("DOCKER_HOST", "ssh://remote")
	t.Setenv("COMPOSE_PROJECT_NAME", "someone_else")
	t.Setenv("BIOGPT_API_PORT", "4000")
	t.Setenv("MAPCORE_DATABASE_URL", "ignored")
	t.Setenv("OPENAI_API_KEY", "ignored")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	env, err := runCommand(ctx, "/", "/usr/bin/env", nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"DOCKER_HOST=", "COMPOSE_PROJECT_NAME=", "BIOGPT_API_PORT=", "MAPCORE_DATABASE_URL=", "OPENAI_API_KEY="} {
		if strings.Contains(env, key) {
			t.Fatal("Inherited", key)
		}
	}
}

func TestLocalHealthRequiresPageAndRunner(t *testing.T) {
	for _, tc := range []struct{ redirect, runner, app, want bool }{
		{true, true, true, false}, {false, false, true, false}, {false, true, false, false}, {false, true, true, true},
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if tc.redirect {
				http.Redirect(w, r, "/any", 302)
				return
			}
			if r.URL.Path == "/api/healthz" {
				fmt.Fprintf(w, `{"data":{"status":"ok","biolab_task_runner":{"runner_healthy":%t}}}`, tc.runner)
			} else if r.URL.Path == "/workerspace" && tc.app {
				fmt.Fprint(w, `<script src="/assets/site.js"></script>`)
			}
		}))
		var port int
		if _, err := fmt.Sscanf(server.URL, "http://127.0.0.1:%d", &port); err != nil {
			t.Fatal(err)
		}
		ok := healthy(port)
		server.Close()
		if ok != tc.want {
			t.Fatal(tc)
		}
	}
}

func TestNoComposeAfterReady(t *testing.T) {
	d := testDesktop(t)
	a, err := d.fresh()
	if err != nil {
		t.Fatal(err)
	}
	d.run = func(context.Context, string, string, []string) (string, error) {
		t.Fatal("Unexpected process")
		return "", nil
	}
	a.Ready = true
	if err = d.deploy(a); err == nil {
		t.Fatal("Recreated deployment")
	}
	a.Linked = true
	a.Ready = false
	if err = d.deploy(a); err == nil {
		t.Fatal("Recreated linked deployment")
	}
	if _, err = os.Stat(a.Root); !os.IsNotExist(err) {
		t.Fatal("Created files")
	}
}

func TestDockerPublisherAndNestedCode(t *testing.T) {
	for _, failAt := range []int{0, 1, 2} {
		d := testDesktop(t)
		app := d.home + "/Docker test.app"
		var count int
		d.run = func(_ context.Context, _ string, bin string, args []string) (string, error) {
			count++
			if bin != "/usr/bin/codesign" || len(args) != 4 || args[0] != "--verify" || args[1] != "--strict" || args[3] != app {
				t.Fatal("Invalid Docker verification", bin, args)
			}
			if count == 1 && args[2] != "-R="+dockerSigner || count == 2 && args[2] != "--deep" {
				t.Fatal("Publisher requirement must not be applied recursively", args)
			}
			if count == failAt {
				return "", fmt.Errorf("not trusted")
			}
			return "", nil
		}
		err := d.trustedDocker(app, true)
		if (err == nil) != (failAt == 0) || (failAt > 0 && count != failAt) || (failAt == 0 && count != 2) {
			t.Fatal("Failed to verify publisher and helpers", err)
		}
	}
}

func TestDownloadProgressBoundedSafeAndPartial(t *testing.T) {
	d := testDesktop(t)
	var reports []string
	d.report = func(step int, msg string) {
		if step != 3 || strings.Contains(msg, "secret") {
			t.Fatal("Untrusted build log exposed")
		}
		reports = append(reports, msg)
	}
	p := &buildProgress{d: d}
	for _, s := range []string{
		"#1 9.21 BIOGPT_DOWN", "LOAD codex.tgz 42%\r\n",
		"#1 9.23 BIOGPT_DOWNLOAD codex.tgz 142%\n#2 0.4 BIOGPT_DOWNLOAD secret 90%\n",
		"#2 3.6 Collecting secret\n#2 3.6 Downloading secret\n",
		"#2 " + strings.Repeat("x", 40000) + " BIOGPT_DOWNLOAD torch 99%\n",
		"#2 4 BIOGPT_SOURCE_RETRY pip\n#3 11.0 BIOGPT_DOWNLOAD torchvision 100%\n",
	} {
		n, err := p.Write([]byte(s))
		if err != nil || n != len(s) || len(p.buf) > 8192 {
			t.Fatal("Progress stream failed")
		}
	}
	if len(reports) != 4 || reports[0] != "Downloading Codex · 42%" || !strings.Contains(reports[2], "retrying") || reports[3] != "Downloading Torchvision · 100%" {
		t.Fatal(reports)
	}
}

func TestOfflineVerificationNeverInstalls(t *testing.T) {
	d := testDesktop(t)
	d.run = func(context.Context, string, string, []string) (string, error) {
		t.Fatal("Offline verification started a process")
		return "", nil
	}
	old := payloadSHA
	t.Cleanup(func() { payloadSHA = old })
	payloadSHA = fixture(t, d, "")
	if err := d.verify(); err != nil {
		t.Fatal(err)
	}
	payloadSHA = strings.Repeat("f", 64)
	if err := d.start(); err == nil {
		t.Fatal("Corrupted application accepted")
	}
	files, err := os.ReadDir(d.data)
	if err != nil || len(files) != 0 {
		t.Fatal("Wrote to installation before verification", files, err)
	}
	if d.inApplications() {
		t.Fatal("Downloads should not be treated as installed")
	}
	d.bundle = d.home + "/Applications/BioGPT.app"
	if !d.inApplications() {
		t.Fatal("Personal application not recognized")
	}
	d.bundle = "/Applications/BioGPT.app"
	if !d.inApplications() {
		t.Fatal("System application not recognized")
	}
}
