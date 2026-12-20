//go:build darwin || linux

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	second = time.Second
	minute = time.Minute
)

var required = []string{"mapcore-db", "redis", "backend", "biolab-runner", "frontend"}

// A short, fixed environment also keeps an inherited remote DOCKER_HOST,
// project secrets and untrusted Compose overrides out of child processes.
type command func(context.Context, string, string, []string) (string, error)

func runCommand(ctx context.Context, dir, bin string, args []string) (string, error) {
	cmd := exec.CommandContext(ctx, bin, args...)
	cmd.Dir = dir
	cmd.WaitDelay = 3 * second
	cmd.Env = []string{"PATH=/Applications/Docker.app/Contents/Resources/bin:/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin", "NO_COLOR=1", "BUILDKIT_PROGRESS=plain", "COMPOSE_PROGRESS=plain", "LANG=en_US.UTF-8"}
	for _, k := range []string{"HOME", "USER", "LOGNAME", "TMPDIR", "__CF_USER_TEXT_ENCODING"} {
		if v := os.Getenv(k); v != "" {
			cmd.Env = append(cmd.Env, k+"="+v)
		}
	}
	// Error output can include tokens from the daemon. Never display it.
	var out bytes.Buffer
	cmd.Stdout = &out
	if monitor, ok := ctx.Value(progressKey{}).(*buildProgress); ok {
		cmd.Stdout, cmd.Stderr = monitor, monitor
	}
	err := cmd.Run()
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	return strings.TrimSpace(out.String()), err
}

func (d *desktop) exec(dir string, timeout time.Duration, bin string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if bin == d.docker && len(args) >= 6 && args[2] == "compose" && args[len(args)-3] == "build" {
		ctx = context.WithValue(ctx, progressKey{}, &buildProgress{d: d})
	}
	return d.run(ctx, dir, bin, args)
}
func (d *desktop) cli(dir string, timeout time.Duration, args ...string) (string, error) {
	if d.docker == "" || !filepath.IsAbs(d.docker) || !filepath.IsAbs(d.socket) {
		return "", errors.New("Local Docker Desktop is unavailable.")
	}
	cmd := append([]string{"--host", "unix://" + d.socket}, args...)
	output, err := d.exec(dir, timeout, d.docker, cmd...)
	if errors.Is(err, context.DeadlineExceeded) && len(args) > 0 {
		// Container metadata may be unusually slow after Docker wakes up.
		// Never repeat a start, compose deployment or other mutation.
		switch args[0] {
		case "ps", "inspect":
			return d.exec(dir, 35*second, d.docker, cmd...)
		}
		if (len(args) == 2 && args[0] == "buildx" && args[1] == "version") ||
			(len(args) == 3 && args[0] == "compose" && args[1] == "up" && args[2] == "--help") {
			return d.exec(dir, 35*second, d.docker, cmd...)
		}
	}
	return output, err
}

type service struct {
	ID, Name, Project, Root, Service, Files, State, Health string
	Ports                                                  map[string][]struct{ HostIP, HostPort string }
}
type inventory map[string]service

func (all inventory) ready(keys ...string) bool {
	if len(keys) == 0 {
		keys = required
	}
	for _, key := range keys {
		c := all[key]
		if c.State != "running" || c.Health != "healthy" {
			return false
		}
	}
	return true
}

func (s service) port(container string) int {
	for _, p := range s.Ports[container+"/tcp"] {
		if p.HostIP == "127.0.0.1" || p.HostIP == "0.0.0.0" || p.HostIP == "" {
			if n, err := strconv.Atoi(p.HostPort); err == nil && n >= 1024 && n <= 65535 {
				return n
			}
		}
	}
	return 0
}

// Never fetch Config.Env or an entire docker inspect document.
const inspectFields = `{"ID":{{json .Id}},"Name":{{json .Name}},"Project":{{json (index .Config.Labels "com.docker.compose.project")}},"Root":{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},"Service":{{json (index .Config.Labels "com.docker.compose.service")}},"Files":{{json (index .Config.Labels "com.docker.compose.project.config_files")}},"State":{{json .State.Status}},"Health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}""{{end}},"Ports":{{json .HostConfig.PortBindings}}}`

var dockerID = regexp.MustCompile("^[0-9a-f]{64}$")

func (d *desktop) inspect(filters ...string) ([]service, error) {
	list := []string{"ps", "-a", "--no-trunc", "-q"}
	for _, filter := range filters {
		list = append(list, "--filter", filter)
	}
	text, err := d.cli("/", 25*second, list...)
	if err != nil {
		return nil, err
	}
	ids := strings.Fields(text)
	if len(ids) == 0 {
		return nil, nil
	}
	if len(ids) > 500 {
		return nil, errors.New("Unexpected service count.")
	}
	for _, id := range ids {
		if !dockerID.MatchString(id) {
			return nil, errors.New("Unexpected container ID.")
		}
	}
	text, err = d.cli("/", 20*second, append([]string{"inspect", "--type", "container", "--format", inspectFields}, ids...)...)
	if err != nil {
		return nil, err
	}
	var rows []service
	dec := json.NewDecoder(strings.NewReader(text))
	for _, id := range ids {
		var s service
		if dec.Decode(&s) != nil || s.ID != id {
			return nil, errors.New("Docker inventory changed while reading.")
		}
		rows = append(rows, s)
	}
	return rows, nil
}

func (d *desktop) collect(a install) (inventory, error) {
	rows, err := d.inspect("label=com.docker.compose.project="+a.Project, "name=^/"+a.Project+"-")
	if err != nil {
		return nil, err
	}
	m := inventory{}
	for _, s := range rows {
		for _, key := range required {
			if s.Service == key && s.Name == "/"+a.Project+"-"+key+"-1" {
				if s.Project != a.Project || s.Root != a.Root || m[key].ID != "" {
					return nil, errors.New(d.t("同名服务的安装位置不同，未做修改。", "A service belongs to another folder. No changes made."))
				}
				m[key] = s
			}
		}
	}
	return m, nil
}

// Discover by Compose metadata. Detect incomplete installs even if the
// frontend has been removed. Never "repair" by pointing at a new project.
func (d *desktop) discover() ([]install, error) {
	rows, err := d.inspect("label=com.docker.compose.project", "name=-(frontend|mapcore-db|biolab-runner|backend)-1$")
	if err != nil {
		return nil, err
	}
	projects := map[string]bool{}
	var apps []install
	for _, s := range rows {
		if !strings.Contains(s.Files, "docker-compose.mapcore.yml") || projects[s.Project] {
			continue
		}
		projects[s.Project] = true
		a := install{Schema: 1, Linked: true, Ready: true, Root: s.Root, Project: s.Project}
		if !projectName.MatchString(s.Project) || !safeDir(a.Root) ||
			!regular(filepath.Join(a.Root, "scripts/deployment_bootstrap.py")) ||
			!regular(filepath.Join(a.Root, "instance/mapcore/deploy.env")) ||
			!regular(filepath.Join(a.Root, "docker-compose.mapcore.yml")) || !regular(filepath.Join(a.Root, ".env")) {
			return nil, d.missing()
		}
		all, err := d.collect(a)
		if err != nil {
			return nil, err
		}
		a.Web = all["frontend"].port("80")
		a.API = all["backend"].port("5000")
		a.Login = all["backend"].port("1456")
		if len(all) != len(required) || a.Web*a.API*a.Login == 0 {
			return nil, d.missing()
		}
		apps = append(apps, a)
	}
	return apps, nil
}

func (d *desktop) missing() error {
	return errors.New(d.t("未找到完整的原部署。请检查 Docker 和原目录，未创建新数据库。", "Original services are incomplete. Check Docker and the original folder. No new database was created."))
}

func (d *desktop) compose(a install, timeout time.Duration, args ...string) error {
	cmd := []string{"compose", "-p", a.Project, "--env-file", ".env", "--env-file", "instance/mapcore/deploy.env", "-f", "docker-compose.yml", "-f", "docker-compose.mapcore.yml"}
	_, err := d.cli(a.Root, timeout, append(cmd, args...)...)
	return err
}

func (d *desktop) deploy(a install) error {
	if a.Linked || a.Ready || a.Root != d.appRoot() || !ours.MatchString(a.Project) {
		return d.missing()
	}
	d.report(2, d.t("正在准备本机配置…", "Preparing local settings…"))
	if _, err := d.cli(a.Root, 20*second, "buildx", "version"); err != nil {
		return errors.New(d.t("请更新 Docker Desktop，缺少 Buildx。", "Install a Docker Desktop version with Buildx."))
	}
	if !regular(filepath.Join(a.Root, "instance/mapcore/deploy.env")) {
		return d.missing()
	}
	d.report(3, d.t("正在下载依赖并构建镜像，首次可能需要几十分钟。", "Downloading dependencies and building images. First setup can take tens of minutes."))
	if err := d.compose(a, 180*minute, "--progress", "plain", "build", "backend", "frontend"); err != nil {
		return err
	}
	d.report(3, d.t("正在准备 Specialist 基础环境…", "Preparing the Specialist image…"))
	if _, err := d.cli(a.Root, 15*minute, "build", "-f", "Dockerfile", "--build-arg", "BACKEND_IMAGE="+a.Project+"-backend:local", "-t", a.Project+"-worker:local", "."); err != nil {
		return err
	}
	d.report(4, d.t("正在启动 PostgreSQL 和 Redis…", "Starting PostgreSQL and Redis…"))
	if err := d.compose(a, 20*minute, "up", "-d", "--wait", "--no-recreate", "--wait-timeout", "180", "mapcore-db", "redis"); err != nil {
		return err
	}
	if err := d.compose(a, 5*minute, "run", "--rm", "--no-deps", "-T", "backend", "python", "scripts/deployment_bootstrap.py", "initialize"); err != nil {
		return err
	}
	d.report(4, d.t("正在启动 BioGPT 和任务服务…", "Starting BioGPT and the task runner…"))
	return d.compose(a, 6*minute, "up", "-d", "--no-recreate", "--no-deps", "--no-build", "--wait", "--wait-timeout", "210", "backend", "biolab-runner", "frontend")
}

var localHTTP = &http.Client{Transport: &http.Transport{}, Timeout: 5 * second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

func healthy(port int) bool {
	addr := fmt.Sprintf("http://127.0.0.1:%d", port)
	resp, err := localHTTP.Get(addr + "/api/healthz")
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	var v struct {
		Data struct {
			Status string
			Runner struct {
				Healthy bool `json:"runner_healthy"`
			} `json:"biolab_task_runner"`
		}
	}
	if resp.StatusCode != 200 || json.NewDecoder(io.LimitReader(resp.Body, 256<<10)).Decode(&v) != nil || v.Data.Status != "ok" || !v.Data.Runner.Healthy {
		return false
	}
	page, err := localHTTP.Get(addr + "/workerspace")
	if err != nil {
		return false
	}
	defer page.Body.Close()
	b, err := io.ReadAll(io.LimitReader(page.Body, 128<<10))
	return err == nil && page.StatusCode == 200 && bytes.Contains(b, []byte("/assets/"))
}

func (d *desktop) await(a install, timeout time.Duration, keys ...string) error {
	until := time.Now().Add(timeout)
	for time.Now().Before(until) {
		all, err := d.collect(a)
		if err != nil {
			return err
		}
		if all.ready(keys...) {
			if len(keys) > 0 {
				return nil
			}
			if all["frontend"].port("80") != a.Web || all["backend"].port("5000") != a.API || all["backend"].port("1456") != a.Login {
				return d.missing()
			}
			if healthy(a.Web) {
				return nil
			}
		}
		time.Sleep(1500 * time.Millisecond)
	}
	return errors.New(d.t("服务尚未就绪，请检查 Docker 后重试。没有重建服务。", "Services not ready. Check Docker and retry. No services were recreated."))
}

func (d *desktop) launch(a install) error {
	all, err := d.collect(a)
	if err != nil {
		return err
	}
	for _, svc := range all {
		switch svc.State {
		case "running", "restarting", "created", "exited":
		default:
			return errors.New(d.t("发现已暂停或不可用的容器，保留其状态。", "A container is paused or unavailable. Its state is preserved."))
		}
	}
	if len(all) != len(required) {
		if a.Linked || a.Ready {
			return d.missing()
		}
		if err = d.deploy(a); err != nil {
			return err
		}
	} else {
		if all["frontend"].port("80") != a.Web || all["backend"].port("5000") != a.API || all["backend"].port("1456") != a.Login {
			return d.missing()
		}
		if !all.ready() {
			d.report(4, d.t("正在唤醒原服务…", "Starting stopped services…"))
			for _, k := range required {
				if k == "backend" {
					if err = d.await(a, 2*minute, "mapcore-db", "redis"); err != nil {
						return err
					}
				}
				s := all[k]
				if s.State == "exited" || s.State == "created" {
					if _, err = d.cli(a.Root, 2*minute, "start", s.ID); err != nil {
						return err
					}
				}
			}
		}
	}
	d.report(5, d.t("正在检查工作区和任务服务…", "Checking the workspace and task runner…"))
	if err = d.await(a, 3*minute); err != nil {
		return err
	}
	if !a.Ready {
		a.Ready = true
		return d.save(a)
	}
	return nil
}
