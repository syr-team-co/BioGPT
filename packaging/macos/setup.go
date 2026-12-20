//go:build darwin || linux

package main

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"time"
)

type status struct {
	Phase       string
	Message     string
	Step        int
	NeedsDocker bool
	Choices     []string
	URL, Note   string
}
type setup struct {
	sync.Mutex
	d         *desktop
	state     status
	choices   []install
	host, key string
	last      time.Time
}

func newSetup(d *desktop, host string) *setup {
	s := &setup{d: d, host: host, key: token(32), last: time.Now(), state: status{Phase: "welcome", NeedsDocker: absent(dockerApp)}}
	d.report = func(step int, msg string) { s.Lock(); s.state.Message = msg; s.state.Step = step; s.Unlock() }
	return s
}

func (s *setup) fail(err error) {
	s.Lock()
	defer s.Unlock()
	s.state.Phase = "error"
	s.state.NeedsDocker = absent(dockerApp)
	s.last = time.Now()
	// Do not expose subprocess output, credentials, command arguments or local
	// paths from OS errors to a browser. Show specific safe launcher messages.
	var e *exec.ExitError
	var file *os.PathError
	why := err.Error()
	if errors.As(err, &e) || errors.As(err, &file) || strings.Contains(why, "deadline exceeded") {
		why = s.d.t("请检查 Docker Desktop、磁盘空间和下载网络后重试。已保留现有文件。", "Check Docker Desktop, disk space and network, then retry. Existing data is preserved.")
	}
	if s.state.Message != "" {
		why = s.state.Message + " · " + why
	}
	s.state.Message = why
}

func (s *setup) begin(index string, auto bool) bool {
	s.Lock()
	defer s.Unlock()
	if s.state.Phase == "busy" || s.state.Phase == "ready" {
		return false
	}
	var selected *install
	if s.state.Phase == "choose" {
		i, err := strconv.Atoi(index)
		if err != nil || i < 0 || i >= len(s.choices) {
			return false
		}
		copy := s.choices[i]
		selected = &copy
	} else if index != "" {
		return false
	}
	allowed := s.state.NeedsDocker && !auto
	s.state = status{Phase: "busy", Step: 1, Message: s.d.t("正在检查本机 Docker…", "Checking local Docker…")}
	s.last = time.Now()
	go func() {
		if err := s.workflow(selected, allowed, auto); err != nil {
			s.fail(err)
		}
	}()
	return true
}

func (s *setup) workflow(selected *install, allowDocker, auto bool) error {
	d := s.d
	a, err := d.load()
	if err != nil {
		return err
	}
	if (a != nil || !absent(d.appRoot())) && absent(dockerApp) {
		return errors.New(d.t("请先恢复原 Docker Desktop 及其数据，再启动 BioGPT。", "Restore your original Docker Desktop and data before launching BioGPT."))
	}
	if err = d.connect(allowDocker); err != nil {
		return err
	}
	if a == nil {
		if auto {
			return d.missing()
		}
		existing, err := d.discover()
		if err != nil {
			return err
		}
		if selected != nil {
			for _, item := range existing {
				if item == *selected {
					a = selected
					break
				}
			}
			if a == nil {
				return d.missing()
			}
			if err = d.save(*a); err != nil {
				return err
			}
		} else if len(existing) > 0 {
			s.Lock()
			defer s.Unlock()
			s.choices = existing
			s.state = status{Phase: "choose", Step: 2}
			for _, choice := range existing {
				s.state.Choices = append(s.state.Choices, choice.Root)
			}
			s.last = time.Now()
			return nil
		} else {
			if !absent(d.appRoot()) {
				return d.missing()
			}
			fresh, err := d.fresh()
			if err != nil {
				return err
			}
			if err = d.extract(fresh, payloadSHA); err != nil {
				return err
			}
			a = &fresh
		}
	}
	note := ""
	if !auto {
		app, err := d.installApp()
		if err != nil {
			return err
		}
		if err = d.shortcut(app); err != nil {
			note = d.t("未获桌面写入权限；请从“应用程序”打开 BioGPT。", "Desktop shortcut unavailable. Open BioGPT from Applications instead.")
		}
	}
	if err = d.launch(*a); err != nil {
		return err
	}
	s.Lock()
	defer s.Unlock()
	s.state = status{Phase: "ready", Step: 5, URL: a.url(), Note: note}
	s.last = time.Now()
	return nil
}

func (s *setup) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if r.Host != s.host || r.URL.RawQuery != "" {
		http.NotFound(w, r)
		return
	}
	if r.Method == "GET" && r.URL.Path == "/" {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Write(page)
		return
	}
	if r.Header.Get("Authorization") != "Bearer "+s.key {
		http.Error(w, "Forbidden", 403)
		return
	}
	if r.Method == "POST" && r.URL.Path == "/start" && r.Header.Get("Origin") == "http://"+s.host {
		b, err := io.ReadAll(io.LimitReader(r.Body, 10))
		if err != nil || len(b) > 5 || !s.begin(string(b), false) {
			http.Error(w, "Unavailable", 409)
			return
		}
		w.WriteHeader(http.StatusAccepted)
		return
	}
	if r.Method == "GET" && r.URL.Path == "/state" {
		s.Lock()
		defer s.Unlock()
		if s.state.Phase != "ready" {
			s.last = time.Now()
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(s.state)
		return
	}
	http.Error(w, "Invalid request", 400)
}
