//go:build darwin || linux

package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const (
	dockerApp    = "/Applications/Docker.app"
	dockerSigner = `anchor apple generic and identifier "com.docker.docker" and certificate leaf[subject.OU] = "9BNSXJN65R"`
)

func dockerURL(arch string) (string, error) {
	if arch != "amd64" && arch != "arm64" {
		return "", errors.New("Unsupported CPU")
	}
	return "https://desktop.docker.com/mac/main/" + arch + "/Docker.dmg", nil
}

func (d *desktop) open(target string) error {
	_, err := d.exec("/", 18*second, "/usr/bin/open", target)
	return err
}

// The volume is read-only. Verify publisher identity independently of HTTPS.
// No system security settings or user-installed binaries are changed.
func (d *desktop) trustedDocker(app string, deep bool) error {
	bad := errors.New(d.t("无法核实 Docker 的签名，已停止。请使用官方安装包。", "Docker signature check failed. Obtain Docker Desktop from Docker."))
	// Match the publisher and bundle ID on the parent only. Helpers
	// inside Docker.app have separate identifiers.
	if _, err := d.exec("/", 5*minute, "/usr/bin/codesign", "--verify", "--strict", "-R="+dockerSigner, app); err != nil {
		return bad
	}
	if deep {
		if _, err := d.exec("/", 5*minute, "/usr/bin/codesign", "--verify", "--strict", "--deep", app); err != nil {
			return bad
		}
	}
	return nil
}

func (d *desktop) downloadDocker() error {
	if runtime.GOOS != "darwin" || !absent(dockerApp) {
		return errors.New("Docker installation not applicable.")
	}
	download, err := dockerURL(runtime.GOARCH)
	if err != nil {
		return err
	}
	d.report(1, d.t("正在从 Docker 官网下载 Docker Desktop…", "Downloading Docker Desktop from Docker…"))
	tmp, err := os.MkdirTemp("", "BioGPT-Docker-")
	if err != nil {
		return err
	}
	image := filepath.Join(tmp, "Docker.dmg")
	mount := filepath.Join(tmp, "volume")
	// Never recursively delete a mount, even if the OS refused to detach it.
	defer os.Remove(tmp)
	defer os.Remove(image)
	if _, err = d.exec("/", 65*minute, "/usr/bin/curl", "--disable", "--proto", "=https", "--proto-redir", "=https", "--location", "--fail", "--silent", "--connect-timeout", "25", "--retry", "3", "--max-time", "3600", "--output", image, download); err != nil {
		return errors.New(d.t("Docker 下载未完成。请检查网络，或先从官网下载 Docker Desktop 再重试。", "Docker download failed. Check your network or install Docker Desktop from Docker, then retry."))
	}
	d.report(1, d.t("正在检查 Docker 的签名和公证…", "Checking Docker's signature and macOS approval…"))
	if err = os.Mkdir(mount, 0700); err != nil {
		return err
	}
	defer os.Remove(mount)
	if _, err = d.exec("/", 6*minute, "/usr/bin/hdiutil", "attach", image, "-nobrowse", "-readonly", "-mountpoint", mount); err != nil {
		return err
	}
	defer d.exec("/", minute, "/usr/bin/hdiutil", "detach", mount)
	app := filepath.Join(mount, "Docker.app")
	if err = d.trustedDocker(app, true); err != nil {
		return err
	}
	if _, err = d.exec("/", 6*minute, "/usr/sbin/spctl", "--assess", "--type", "execute", app); err != nil {
		return errors.New(d.t("macOS 未批准此 Docker 应用，已停止。", "macOS did not approve the Docker application."))
	}

	d.report(1, d.t("请确认 macOS 的 Docker 安装授权。", "Approve the macOS prompt for the official Docker installer."))
	if !absent(dockerApp) {
		return errors.New("A Docker app appeared. Please retry.")
	}
	// Quote every path as a single argument. The only privileged program is
	// Docker's signed installer. Check identity again in that invocation.
	const installScript = `on run argv
 set appPath to item 1 of argv
 set checkPolicy to item 2 of argv
 set commandText to "[ ! -e /Applications/Docker.app ] && [ ! -L /Applications/Docker.app ] && /usr/bin/codesign --verify --strict " & quoted form of checkPolicy & " " & quoted form of appPath & " && /usr/bin/codesign --verify --strict --deep " & quoted form of appPath & " && " & quoted form of (appPath & "/Contents/MacOS/install")
 do shell script commandText with administrator privileges
end run`
	if _, err = d.exec("/", 20*minute, "/usr/bin/osascript", "-e", installScript, app, "-R="+dockerSigner); err != nil {
		return errors.New(d.t("Docker 安装未完成。可从官网下载 Docker Desktop 安装后重试。", "Docker setup was cancelled or failed. Install Docker Desktop separately or retry."))
	}
	return nil
}

func (d *desktop) engineAvailable() bool {
	// Ignore the CLI's current context. Never start, query or write to remote hosts.
	candidates := []string{filepath.Join(d.home, ".docker/run/docker.sock"), "/var/run/docker.sock"}
	for _, socket := range candidates {
		st, err := os.Stat(socket)
		if err != nil || st.Mode()&os.ModeSocket == 0 {
			continue
		}
		d.socket = socket
		text, err := d.cli("/", 9*second, "info", "--format", "{{.OSType}}|{{.Architecture}}|{{.OperatingSystem}}")
		if err == nil && strings.Contains(text, "Docker Desktop") && (strings.HasPrefix(text, "linux|aarch64|") || strings.HasPrefix(text, "linux|arm64|") || strings.HasPrefix(text, "linux|x86_64|") || strings.HasPrefix(text, "linux|amd64|")) {
			return true
		}
	}
	d.socket = ""
	return false
}

func (d *desktop) connect(allowInstall bool) error {
	if runtime.GOOS != "darwin" {
		return errors.New("Use the macOS app on a Mac.")
	}
	if absent(dockerApp) {
		if !allowInstall {
			return errors.New(d.t("本机没有 Docker Desktop，请先确认安装。", "Docker Desktop is not installed. Confirm setup first."))
		}
		if err := d.downloadDocker(); err != nil {
			return err
		}
	}
	if err := d.trustedDocker(dockerApp, false); err != nil {
		return err
	}
	d.docker = filepath.Join(dockerApp, "Contents/Resources/bin/docker")
	if !d.engineAvailable() {
		d.report(1, d.t("请在 Docker Desktop 确认首次设置和使用条款，然后回到此页。", "Complete first-time setup and review the terms in Docker Desktop, then return here."))
		if err := d.open(dockerApp); err != nil {
			return err
		}
		until := time.Now().Add(10 * minute)
		for !d.engineAvailable() {
			if time.Now().After(until) {
				return errors.New(d.t("请先完成 Docker Desktop 设置，再重试。", "Finish Docker Desktop setup and retry."))
			}
			time.Sleep(3 * second)
		}
	}
	text, err := d.cli("/", 15*second, "compose", "up", "--help")
	if err != nil || !strings.Contains(text, "--wait-timeout") {
		return errors.New(d.t("请将 Docker Desktop 更新至支持 Compose v2 的版本。", "Update Docker Desktop to a recent Compose v2 release."))
	}
	return nil
}

func (d *desktop) shortcut(app string) error {
	for i := 1; i <= 99; i++ {
		name := "BioGPT.app"
		if i > 1 {
			name = fmt.Sprintf("BioGPT (%d).app", i)
		}
		link := filepath.Join(d.home, "Desktop", name)
		if target, err := os.Readlink(link); err == nil && target == app {
			return nil
		}
		if absent(link) {
			return os.Symlink(app, link)
		}
	}
	return errors.New("No unused shortcut name.")
}

func (d *desktop) inApplications() bool {
	return d.bundle == "/Applications/BioGPT.app" || d.bundle == filepath.Join(d.home, "Applications", "BioGPT.app")
}

// Copy only the launcher bundle, never a user's project, and never modify it in
// place. Data lives in Application Support, outside any downloaded bundle.
func (d *desktop) installApp() (string, error) {
	apps := filepath.Join(d.home, "Applications")
	dest := filepath.Join(apps, "BioGPT.app")
	if d.bundle == dockerApp {
		return "", errors.New("Unexpected app location.")
	}
	if d.inApplications() {
		return d.bundle, nil
	}
	if err := os.MkdirAll(apps, 0755); err != nil || !safeDir(apps) {
		return "", errors.New("Check access to ~/Applications.")
	}
	if !absent(dest) {
		if safeDir(dest) && sameBuild(d.bundle, dest) {
			return dest, nil
		}
		return "", errors.New(d.t("个人应用程序目录中已有其他版本的 BioGPT，未覆盖。请打开原版或先移走旧的 .app。", "A different BioGPT app already exists in ~/Applications. Open it or move the old .app first."))
	}
	tmp, err := os.MkdirTemp(apps, ".biogpt-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(tmp)
	staged := filepath.Join(tmp, "BioGPT.app")
	if _, err = d.exec("/", 2*minute, "/usr/bin/ditto", d.bundle, staged); err != nil {
		return "", err
	}
	if !sameBuild(d.bundle, staged) || !absent(dest) {
		return "", errors.New("Application copy did not match.")
	}
	if err = os.Rename(staged, dest); err != nil {
		return "", err
	}
	return dest, nil
}

func sameBuild(a, b string) bool {
	for _, name := range []string{"Contents/MacOS/BioGPT", "Contents/Resources/BioGPT.zip", "Contents/Info.plist"} {
		p := filepath.Join(a, name)
		q := filepath.Join(b, name)
		if !regular(p) || !regular(q) {
			return false
		}
		first, err := os.ReadFile(p)
		if err != nil {
			return false
		}
		second, err := os.ReadFile(q)
		if err != nil || !bytes.Equal(first, second) {
			return false
		}
	}
	return true
}
