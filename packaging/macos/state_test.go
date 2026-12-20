//go:build darwin || linux

package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testDesktop(t *testing.T) *desktop {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	d := &desktop{home: base, data: filepath.Join(base, "测试 data"), bundle: filepath.Join(base, "BioGPT.app"), docker: "/usr/bin/docker", socket: "/var/run/docker.sock", test: true, report: func(int, string) {}}
	for _, p := range []string{d.data, filepath.Join(base, "Desktop"), filepath.Dir(d.archive())} {
		if err := os.MkdirAll(p, 0700); err != nil {
			t.Fatal(err)
		}
	}
	return d
}

func fixture(t *testing.T, d *desktop, extra string) string {
	var buf bytes.Buffer
	z := zip.NewWriter(&buf)
	contents := map[string]string{
		"LICENSE":                         "license",
		".env.example":                    "BIOGPT_WEB_PORT=3000\nBIOGPT_API_PORT=5000\nBIOGPT_CODEX_LOGIN_PORT=1455\nCORS_ALLOWED_ORIGINS=unused\nSPECIALIST_RUNTIME_IDLE_REAPER_ENABLED=1\n",
		"scripts/deployment_bootstrap.py": "", "front_archive/dist/index.html": "",
		"docker-compose.mapcore.yml": "",
		"docker-compose.yml":         strings.Repeat("      - \"\x24{BIOGPT_WEB_PORT:-3000}:80\"\n", 3),
	}
	if extra != "" {
		contents[extra] = "not allowed"
	}
	for n, v := range contents {
		w, err := z.Create(n)
		if err != nil {
			t.Fatal(err)
		}
		if _, err = w.Write([]byte(v)); err != nil {
			t.Fatal(err)
		}
	}
	if err := z.Close(); err != nil {
		t.Fatal(err)
	}
	if err := saveExclusive(d.archive(), buf.Bytes()); err != nil {
		t.Fatal(err)
	}
	return fmt.Sprintf("%x", sha256.Sum256(buf.Bytes()))
}

func TestRejectMalformedPayloads(t *testing.T) {
	for _, unsafe := range []string{"../payload", "/payload", "scripts/../../payload", "frontend/.env", "instance/config", "files/task", "license", "bad\\path", "./conf"} {
		t.Run(unsafe, func(t *testing.T) {
			d := testDesktop(t)
			h := fixture(t, d, unsafe)
			if _, err := readPayload(d.archive(), h); err == nil {
				t.Fatal("Unsafe payload accepted")
			}
		})
	}
	d := testDesktop(t)
	fixture(t, d, "")
	if _, err := readPayload(d.archive(), strings.Repeat("0", 64)); err == nil {
		t.Fatal("Hash not enforced")
	}
}

func TestExclusiveLaunchAndShortcut(t *testing.T) {
	d := testDesktop(t)
	lock, err := d.lock()
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if second, err := d.lock(); err == nil {
		second.Close()
		t.Fatal("Concurrent launch")
	}
	icon := filepath.Join(d.home, "Desktop", "BioGPT.app")
	if err := saveExclusive(icon, []byte("mine")); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		if err = d.shortcut(d.bundle); err != nil {
			t.Fatal(err)
		}
	}
	b, err := os.ReadFile(icon)
	if string(b) != "mine" || err != nil {
		t.Fatal("Replaced shortcut")
	}
	v, err := os.Readlink(filepath.Join(d.home, "Desktop", "BioGPT (2).app"))
	if err != nil || v != d.bundle || !absent(filepath.Join(d.home, "Desktop", "BioGPT (3).app")) {
		t.Fatal("Repeated shortcut")
	}
}

func TestMetadataRetryOnly(t *testing.T) {
	d := testDesktop(t)
	for _, tc := range []struct {
		cmd  []string
		want int
	}{
		{[]string{"ps", "-a"}, 2}, {[]string{"inspect", "xyz"}, 2}, {[]string{"compose", "up", "--help"}, 2},
		{[]string{"compose", "up", "-d"}, 1}, {[]string{"start", "id"}, 1}, {[]string{"build", "."}, 1},
	} {
		count := 0
		d.run = func(ctx context.Context, dir, bin string, args []string) (string, error) {
			count++
			return "", context.DeadlineExceeded
		}
		d.cli("/", second, tc.cmd...)
		if count != tc.want {
			t.Fatalf("%v: got %d", tc.cmd, count)
		}
	}
}

func TestInitialSettingsNoOverwrite(t *testing.T) {
	d := testDesktop(t)
	digest := fixture(t, d, "")
	a, err := d.fresh()
	if err != nil {
		t.Fatal(err)
	}
	if err = d.extract(a, digest); err != nil {
		t.Fatal(err)
	}
	cfg, err := os.ReadFile(filepath.Join(a.Root, ".env"))
	if err != nil || !bytes.Contains(cfg, []byte("BIOGPT_WEB_PORT="+fmt.Sprint(a.Web))) || !bytes.Contains(cfg, []byte("COMPOSE_PROJECT_NAME="+a.Project)) || bytes.Contains(cfg, []byte("_REAPER_ENABLED=1")) {
		t.Fatal("Incorrect environment")
	}
	comp, err := os.ReadFile(filepath.Join(a.Root, "docker-compose.yml"))
	if err != nil || bytes.Count(comp, []byte("127.0.0.1:")) != 3 {
		t.Fatal("External port")
	}
	name := filepath.Join(a.Root, "instance/mapcore/deploy.env")
	db, err := os.ReadFile(name)
	info, statErr := os.Stat(name)
	if err != nil || statErr != nil || info.Mode().Perm() != 0600 || !bytes.Contains(db, []byte("@mapcore-db:5432/mapcore")) {
		t.Fatal("Private settings")
	}
	if err = d.extract(a, digest); err == nil {
		t.Fatal("Reinstalled in place")
	}
	b, err := d.load()
	if err != nil || b == nil || *b != a {
		t.Fatal("Interrupted installation not recoverable", err)
	}
	a.Ready = true
	if err = d.save(a); err != nil {
		t.Fatal(err)
	}
	if err = d.save(a); err == nil {
		t.Fatal("Replaced a ready installation")
	}
	now, err := os.ReadFile(name)
	if err != nil || !bytes.Equal(db, now) {
		t.Fatal("Existing password was replaced")
	}
	if err = os.Rename(name, name+".backup"); err != nil {
		t.Fatal(err)
	}
	if _, err = d.load(); err == nil {
		t.Fatal("Missing database settings not detected")
	}
}

func TestRefuseLinks(t *testing.T) {
	d := testDesktop(t)
	if err := os.Symlink(d.home, d.appRoot()); err != nil {
		t.Fatal(err)
	}
	h := fixture(t, d, "")
	a, err := d.fresh()
	if err != nil {
		t.Fatal(err)
	}
	if err = d.extract(a, h); err == nil {
		t.Fatal("Followed link")
	}
}

func TestEngineSelection(t *testing.T) {
	for _, arch := range []string{"arm64", "amd64"} {
		u, err := dockerURL(arch)
		if err != nil || u != "https://desktop.docker.com/mac/main/"+arch+"/Docker.dmg" {
			t.Fatalf("Wrong Docker architecture: %s", arch)
		}
	}
	if _, err := dockerURL("../../bad"); err == nil {
		t.Fatal("Unexpected architecture")
	}
}

func TestOwnershipPausedAndMissing(t *testing.T) {
	for _, tc := range []string{"missing", "cross-root", "paused", "bad-id", "different-port"} {
		t.Run(tc, func(t *testing.T) {
			d := testDesktop(t)
			a, err := d.fresh()
			if err != nil {
				t.Fatal(err)
			}
			a.Linked = true
			a.Ready = true
			var ids, rows []string
			for i, k := range required {
				if tc == "missing" && i == 2 {
					continue
				}
				id := fmt.Sprintf("%064x", i+1)
				if tc == "bad-id" && i == 2 {
					id = "not-an-id"
				}
				ids = append(ids, id)
				root, state := a.Root, "running"
				if tc == "cross-root" && i == 2 {
					root = d.home
				}
				if tc == "paused" && i == 1 {
					state = "paused"
				}
				web := a.Web
				if tc == "different-port" {
					web++
				}
				rows = append(rows, fmt.Sprintf(`{"ID":"%s","Project":"%s","Name":"/%s-%s-1","Service":"%s","Root":"%s","State":"%s","Health":"healthy","Ports":{"80/tcp":[{"HostPort":"%d"}],"5000/tcp":[{"HostPort":"%d"}],"1456/tcp":[{"HostPort":"%d"}]}}`, id, a.Project, a.Project, k, k, root, state, web, a.API, a.Login))
			}
			d.run = func(ctx context.Context, dir, bin string, args []string) (string, error) {
				if args[0] != "--host" || args[1] != "unix:///var/run/docker.sock" {
					t.Fatal("Unexpected Docker endpoint")
				}
				switch args[2] {
				case "ps":
					return strings.Join(ids, "\n"), nil
				case "inspect":
					return strings.Join(rows, "\n"), nil
				default:
					t.Fatal("Unexpected write", args[2])
				}
				return "", nil
			}
			if err := d.launch(a); err == nil {
				t.Fatal("Untrusted install launched")
			}
		})
	}
}

func TestExistingDeploymentIsOnlyOfferedForLinking(t *testing.T) {
	d := testDesktop(t)
	h := fixture(t, d, "")
	a, err := d.fresh()
	if err != nil {
		t.Fatal(err)
	}
	if err = d.extract(a, h); err != nil {
		t.Fatal(err)
	}
	source := a.Root
	var ids, rows []string
	for i, key := range required {
		id := fmt.Sprintf("%064x", i+1)
		ids = append(ids, id)
		rows = append(rows, fmt.Sprintf(
			`{"ID":"%s","Name":"/known-%s-1","Service":"%s","Project":"known","Root":"%s","Files":"%s/docker-compose.yml,%s/docker-compose.mapcore.yml","State":"exited","Ports":{"80/tcp":[{"HostIp":"127.0.0.1","HostPort":"3004"}],"5000/tcp":[{"HostPort":"5004"}],"1456/tcp":[{"HostPort":"1458"}]}}`, id, key, key, source, source, source))
	}
	d.run = func(_ context.Context, _ string, _ string, args []string) (string, error) {
		switch args[2] {
		case "ps":
			return strings.Join(ids, "\n"), nil
		case "inspect":
			return strings.Join(rows, "\n"), nil
		}
		t.Fatalf("Discovery mutated existing service %v", args)
		return "", nil
	}
	apps, err := d.discover()
	want := install{Schema: 1, Project: "known", Root: source, Web: 3004, API: 5004, Login: 1458, Linked: true, Ready: true}
	if err != nil || len(apps) != 1 || apps[0] != want {
		t.Fatalf("Invalid link: %v %v", apps, err)
	}
	ids, rows = ids[:4], rows[:4]
	if _, err = d.discover(); err == nil {
		t.Fatal("Should not offer new install after incomplete discovery")
	}
}
