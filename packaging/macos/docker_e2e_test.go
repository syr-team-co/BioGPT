//go:build darwin || linux

package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

// An explicit opt-in, not part of regular tests. Never call discover() or
// use an inherited project name. If interrupted, keep the fixture for inspection.
func TestDockerSandbox(t *testing.T) {
	archive := os.Getenv("BIOGPT_QA_ARCHIVE")
	if archive == "" {
		t.Skip("Set BIOGPT_QA_ARCHIVE to a trusted desktop payload zip")
	}
	proxy := os.Getenv("BIOGPT_QA_PROXY")
	if proxy != "" {
		u, err := url.Parse(proxy)
		if err != nil || u.User != nil || u.Scheme != "http" || u.Host == "" || u.Path != "" || u.RawQuery != "" || u.Fragment != "" {
			t.Fatal("Expected a local HTTP proxy without credentials")
		}
	}
	base, err := os.MkdirTemp("", "biogpt-mac-QA-")
	if err != nil {
		t.Fatal(err)
	}
	base, err = filepath.EvalSymlinks(base)
	if err != nil {
		t.Fatal(err)
	}
	d := &desktop{home: base, data: filepath.Join(base, "测试 Application Support", "BioGPT"), bundle: filepath.Join(base, "BioGPT.app"), test: true,
		docker: "/usr/bin/docker", socket: "/var/run/docker.sock",
		report: func(step int, msg string) { t.Log(time.Now().Format("15:04:05"), step, msg) }}
	if runtime.GOOS == "darwin" {
		h, err := os.UserHomeDir()
		if err != nil {
			t.Fatal(err)
		}
		d.docker = "/Applications/Docker.app/Contents/Resources/bin/docker"
		d.socket = filepath.Join(h, ".docker/run/docker.sock")
	}
	d.run = func(ctx context.Context, dir, exe string, args []string) (string, error) {
		if proxy != "" && len(args) > 4 && args[len(args)-3] == "build" {
			args = append(args[:len(args)-2], "--build-arg", "HTTPS_PROXY="+proxy, "--build-arg", "HTTP_PROXY="+proxy, "backend", "frontend")
		}
		out, err := runCommand(ctx, dir, exe, args)
		if err != nil {
			t.Log("Docker client:", args[2], err)
		}
		return out, err
	}
	lock, err := d.lock()
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if err = os.MkdirAll(filepath.Dir(d.archive()), 0700); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(archive)
	if err != nil {
		t.Fatal(err)
	}
	if err = saveExclusive(d.archive(), b); err != nil {
		t.Fatal(err)
	}
	a, err := d.fresh()
	if err != nil {
		t.Fatal(err)
	}
	if !d.test || !ours.MatchString(a.Project) || a.Linked || a.Ready || !strings.HasPrefix(a.Root, base+"/") {
		t.Fatal("Not an isolated installation")
	}
	t.Log("Sandbox:", base, a.Project, a.Web)
	prev, err := d.collect(a)
	if err != nil || len(prev) != 0 {
		t.Fatal("Refusing to reuse an existing project", err)
	}
	if err = d.extract(a, fmt.Sprintf("%x", sha256.Sum256(b))); err != nil {
		t.Fatal(err)
	}
	// Linux bind mounts preserve UID 0 on directories made from inside the
	// backend. Keep the *fixture's* empty Chroma parent owned by this test
	// user so normal teardown can unlink the database without sudo/chown.
	if err = os.MkdirAll(filepath.Join(a.Root, "instance", "worker_memory_db"), 0700); err != nil {
		t.Fatal(err)
	}
	env, err := os.ReadFile(filepath.Join(a.Root, ".env"))
	if err != nil || bytes.Contains(env, []byte("_REAPER_ENABLED=1")) {
		t.Fatal("Isolation settings")
	}
	start := time.Now()
	if err = d.launch(a); err != nil {
		t.Fatal(err)
	}
	t.Log("Install:", time.Since(start))
	loaded, err := d.load()
	if err != nil || loaded == nil || !loaded.Ready {
		t.Fatal("Bad install record", err)
	}
	a.Ready = true
	if *loaded != a {
		t.Fatal("Record mismatch")
	}
	created, err := d.collect(a)
	if err != nil || len(created) != 5 || !created.ready() {
		t.Fatal("Missing healthy services", err)
	}
	proof := filepath.Join(a.Root, "files", "installation-check.txt")
	if err = saveExclusive(proof, []byte(a.Project)); err != nil {
		t.Fatal(err)
	}

	for _, cold := range []bool{false, true} {
		if cold {
			cmd := []string{"stop", "-t", "20"}
			for _, k := range required {
				if !dockerID.MatchString(created[k].ID) || created[k].Root != a.Root || created[k].Project != a.Project {
					t.Fatal("Unexpected owner")
				}
				cmd = append(cmd, created[k].ID)
			}
			if _, err = d.cli(a.Root, 2*minute, cmd...); err != nil {
				t.Fatal(err)
			}
		}
		start = time.Now()
		if err = d.launch(a); err != nil {
			t.Fatal(err)
		}
		t.Log("Restart cold =", cold, time.Since(start))
		now, err := d.collect(a)
		if err != nil {
			t.Fatal(err)
		}
		for _, key := range required {
			if now[key].ID != created[key].ID {
				t.Fatal("Service replaced", key)
			}
		}
		b, err = os.ReadFile(proof)
		if err != nil || string(b) != a.Project {
			t.Fatal("Test file missing")
		}
	}
	// Release only this randomly named and positively identified sandbox.
	if err = d.compose(a, 5*minute, "down", "--volumes", "--timeout", "20"); err != nil {
		t.Fatal(err)
	}
	if _, err = d.cli(a.Root, minute, "image", "rm", a.Project+"-worker:local", a.Project+"-frontend:local", a.Project+"-backend:local"); err != nil {
		t.Fatal(err)
	}
	if err = os.RemoveAll(base); err != nil {
		t.Fatal(err)
	}
}
