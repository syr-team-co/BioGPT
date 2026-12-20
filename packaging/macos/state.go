//go:build darwin || linux

package main

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
)

// Filled by the packager for each Mach-O slice. The application never downloads
// an arbitrary application payload or consults the developer's checkout.
var payloadSHA string

type install struct {
	Schema          int
	Project         string
	Root            string
	Linked          bool
	Ready           bool
	Web, API, Login int
}

func (a install) url() string { return fmt.Sprintf("http://localhost:%d/workerspace", a.Web) }

type desktop struct {
	home, data, bundle, docker, socket string
	zh, test                           bool
	run                                command
	report                             func(int, string)
}

func (d *desktop) t(zh, en string) string {
	if d.zh {
		return zh
	}
	return en
}

func token(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

var projectName = regexp.MustCompile("^[a-z0-9][a-z0-9_-]{0,60}$")
var ours = regexp.MustCompile("^biogpt-[a-f0-9]{16}$")
var unsafePath = regexp.MustCompile("[\\x00-\\x1f:,$%]")

func regular(name string) bool {
	info, err := os.Lstat(name)
	return err == nil && info.Mode().IsRegular()
}

func absent(name string) bool { _, err := os.Lstat(name); return errors.Is(err, os.ErrNotExist) }

// No symlinks in our own data location or in a path furnished by a container.
func safeDir(name string) bool {
	if !filepath.IsAbs(name) || name == "/" || unsafePath.MatchString(name) || filepath.Clean(name) != name {
		return false
	}
	real, err := filepath.EvalSymlinks(name)
	if err != nil || real != name {
		return false
	}
	info, err := os.Stat(name)
	return err == nil && info.IsDir()
}

func (d *desktop) lock() (*os.File, error) {
	if err := os.MkdirAll(d.data, 0700); err != nil || !safeDir(d.data) {
		return nil, errors.New(d.t("请检查个人应用目录的访问权限。", "Check access to Application Support."))
	}
	f, err := os.OpenFile(filepath.Join(d.data, "launch.lock"), os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, err
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		return nil, errors.New(d.t("BioGPT 已在启动，请查看浏览器。", "BioGPT is already starting. Check the browser."))
	}
	return f, nil
}

func saveExclusive(name string, b []byte) error {
	f, err := os.OpenFile(name, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(b)
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}

func (d *desktop) record() string  { return filepath.Join(d.data, "installation.json") }
func (d *desktop) appRoot() string { return filepath.Join(d.data, "App") }

func (d *desktop) save(a install) error {
	b, err := json.Marshal(a)
	if err != nil {
		return err
	}
	name := d.record()
	if !absent(name) {
		prev, err := d.load()
		if err != nil || prev == nil || prev.Ready || !a.Ready {
			return errors.New("Existing BioGPT installation record preserved.")
		}
		prev.Ready = true
		if *prev != a {
			return errors.New("Cannot change installation identity.")
		}
	}
	tmp := name + "." + token(8)
	if err = saveExclusive(tmp, b); err != nil {
		return err
	}
	return os.Rename(tmp, name)
}

func (d *desktop) load() (*install, error) {
	name := d.record()
	if absent(name) {
		return nil, nil
	}
	var a install
	bad := errors.New(d.t("安装记录或原目录不完整。请恢复原部署，未创建空数据库。", "Installation record or original folder missing. Restore the installation; no empty database was created."))
	if !regular(name) {
		return nil, bad
	}
	b, err := os.ReadFile(name)
	if err != nil || len(b) > 16384 || json.Unmarshal(b, &a) != nil || a.Schema != 1 || !projectName.MatchString(a.Project) || !safeDir(a.Root) ||
		(!a.Linked && (a.Root != d.appRoot() || !ours.MatchString(a.Project))) ||
		(a.Linked && !a.Ready) || !regular(filepath.Join(a.Root, "docker-compose.mapcore.yml")) ||
		!regular(filepath.Join(a.Root, ".env")) || (a.Ready && !regular(filepath.Join(a.Root, "instance/mapcore/deploy.env"))) {
		return nil, bad
	}
	seen := map[int]bool{}
	for _, port := range []int{a.Web, a.API, a.Login} {
		if port < 1024 || port > 65535 || seen[port] {
			return nil, bad
		}
		seen[port] = true
	}
	return &a, nil
}

func readPayload(filename, digest string) (*zip.Reader, error) {
	if !regular(filename) {
		return nil, errors.New("The application archive is missing.")
	}
	raw, err := os.ReadFile(filename)
	if err != nil || len(raw) > 128<<20 || fmt.Sprintf("%x", sha256.Sum256(raw)) != digest {
		return nil, errors.New("BioGPT archive checksum mismatch. Download a verified copy.")
	}
	z, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil {
		return nil, err
	}
	allowed := regexp.MustCompile("^[A-Za-z0-9_.@/-]+$")
	seen := map[string]bool{}
	size := uint64(0)
	for _, f := range z.File {
		n := strings.ToLower(f.Name)
		if !allowed.MatchString(n) || path.Clean(n) != n || n == "." || n == ".." || strings.HasPrefix(n, "../") || path.IsAbs(n) || seen[n] ||
			!f.Mode().IsRegular() || f.UncompressedSize64 > 32<<20 || strings.HasPrefix(n, "files/") || strings.HasPrefix(n, "instance/") || path.Base(n) == ".env" {
			return nil, errors.New("Unsafe or duplicated application entry.")
		}
		size += f.UncompressedSize64
		if size > 256<<20 {
			return nil, errors.New("Unexpected application archive size.")
		}
		seen[n] = true
	}
	for _, name := range []string{"docker-compose.yml", "docker-compose.mapcore.yml", ".env.example", "scripts/deployment_bootstrap.py", "front_archive/dist/index.html", "license"} {
		if !seen[name] {
			return nil, errors.New("Incomplete application archive.")
		}
	}
	return z, nil
}

func reserve(preferred int) (net.Listener, error) {
	addr := fmt.Sprintf("127.0.0.1:%d", preferred)
	ln, err := net.Listen("tcp4", addr)
	if err != nil {
		return net.Listen("tcp4", "127.0.0.1:0")
	}
	return ln, nil
}

func (d *desktop) fresh() (install, error) {
	a := install{Schema: 1, Root: d.appRoot(), Project: "biogpt-" + token(8)}
	for _, v := range []struct {
		p         *int
		preferred int
	}{{&a.Web, 3000}, {&a.API, 5000}, {&a.Login, 1455}} {
		first := v.preferred
		if d.test {
			first = 0
		}
		ln, err := reserve(first)
		if err != nil {
			return a, err
		}
		defer ln.Close()
		*v.p = ln.Addr().(*net.TCPAddr).Port
	}
	return a, nil
}

func (d *desktop) archive() string { return filepath.Join(d.bundle, "Contents/Resources/BioGPT.zip") }

func (d *desktop) extract(a install, digest string) error {
	if !absent(a.Root) || a.Root != d.appRoot() || a.Linked || !absent(d.record()) {
		return errors.New(d.t("原目录不为空，未覆盖文件。", "Existing directory preserved. Cannot overwrite an installation."))
	}
	z, err := readPayload(d.archive(), digest)
	if err != nil {
		return err
	}
	stage, err := os.MkdirTemp(d.data, ".install-")
	if err != nil {
		return err
	}
	// Only our newly-created staging directory, never the installed data.
	defer os.RemoveAll(stage)
	for _, f := range z.File {
		p := filepath.Join(stage, f.Name)
		if err = os.MkdirAll(filepath.Dir(p), 0700); err != nil {
			return err
		}
		in, err := f.Open()
		if err != nil {
			return err
		}
		buf, err := io.ReadAll(io.LimitReader(in, int64(f.UncompressedSize64)+1))
		in.Close()
		if err != nil || uint64(len(buf)) != f.UncompressedSize64 {
			return errors.New("Invalid application payload.")
		}
		if f.Name == "docker-compose.yml" {
			ports := []byte("      - \"\x24{BIOGPT_")
			if bytes.Count(buf, ports) != 3 {
				return errors.New("Unexpected Compose port layout.")
			}
			buf = bytes.ReplaceAll(buf, ports, []byte("      - \"127.0.0.1:\x24{BIOGPT_"))
		}
		if err = saveExclusive(p, buf); err != nil {
			return err
		}
	}
	ini, err := os.ReadFile(filepath.Join(stage, ".env.example"))
	if err != nil {
		return err
	}
	cfg := string(ini)
	for k, v := range map[string]int{"WEB": a.Web, "API": a.API, "CODEX_LOGIN": a.Login} {
		re := regexp.MustCompile("(?m)^BIOGPT_" + k + "_PORT=[0-9]+$")
		if len(re.FindAllString(cfg, -1)) != 1 {
			return errors.New("Unexpected port setting.")
		}
		cfg = re.ReplaceAllString(cfg, fmt.Sprintf("BIOGPT_%s_PORT=%d", k, v))
	}
	cfg = regexp.MustCompile("(?m)^CORS_ALLOWED_ORIGINS=.*").ReplaceAllString(cfg, fmt.Sprintf("CORS_ALLOWED_ORIGINS=http://localhost:%d,http://127.0.0.1:%d", a.Web, a.Web))
	cfg += "\nCOMPOSE_PROJECT_NAME=" + a.Project + "\n"
	for k, v := range map[string]string{"BACKEND": "backend", "FRONTEND": "frontend", "WORKER_BASE": "worker"} {
		cfg += "BIOGPT_" + k + "_IMAGE=" + a.Project + "-" + v + ":local\n"
	}
	if d.test {
		cfg = strings.ReplaceAll(cfg, "_REAPER_ENABLED=1", "_REAPER_ENABLED=0")
	}
	if err = saveExclusive(filepath.Join(stage, ".env"), []byte(cfg)); err != nil {
		return err
	}
	for _, dir := range []string{"files", "instance/mapcore", "instance/codex", "instance/codex-cli", "exports", "logs", "chroma_db"} {
		if err = os.MkdirAll(filepath.Join(stage, dir), 0700); err != nil {
			return err
		}
	}
	// Match deployment_bootstrap.configure for a pristine installation. A
	// private file is generated once and never regenerated on reconnect.
	password := token(32)
	secret := "MAPCORE_POSTGRES_PASSWORD='" + password + "'\nMAPCORE_DATABASE_URL='postgresql+psycopg://mapcore:" + password + "@mapcore-db:5432/mapcore'\n"
	if err = saveExclusive(filepath.Join(stage, "instance/mapcore/deploy.env"), []byte(secret)); err != nil {
		return err
	}
	if err = os.Rename(stage, a.Root); err != nil {
		return err
	}
	return d.save(a)
}
