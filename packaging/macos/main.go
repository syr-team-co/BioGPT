//go:build darwin || linux

package main

import (
	_ "embed"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

//go:embed installer.html
var page []byte

func main() {
	if runtime.GOOS != "darwin" {
		fmt.Println("Open BioGPT.app on macOS.")
		return
	}
	d, err := newDesktop()
	// Offline packaging smoke test for a real Mac: never touch the launch
	// lock, start Docker, install files or open the web UI in this mode.
	if len(os.Args) == 2 && os.Args[1] == "--verify" {
		if err == nil {
			err = d.verify()
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Printf("BioGPT %s: desktop payload SHA-256 %s verified\n", runtime.GOARCH, payloadSHA)
		return
	}
	if err == nil {
		err = d.start()
	}
	if err != nil {
		msg := err.Error()
		if !strings.HasPrefix(msg, "BioGPT") {
			msg = "BioGPT · " + msg
		}
		runAlert(msg)
	}
}

func (d *desktop) verify() error {
	_, err := readPayload(d.archive(), payloadSHA)
	return err
}

func newDesktop() (*desktop, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, err
	}
	home, err = filepath.EvalSymlinks(home)
	if err != nil {
		return nil, err
	}
	bin, err := os.Executable()
	if err != nil {
		return nil, err
	}
	bin, err = filepath.EvalSymlinks(bin)
	if err != nil {
		return nil, err
	}
	app := filepath.Dir(filepath.Dir(filepath.Dir(bin)))
	if !strings.HasSuffix(app, ".app") || filepath.Join(app, "Contents/MacOS/BioGPT") != bin {
		return nil, errors.New("Open BioGPT.app, not its internal executable.")
	}
	d := &desktop{home: home, data: filepath.Join(home, "Library/Application Support/BioGPT"), bundle: app, run: runCommand}
	locale, _ := d.exec("/", 4*second, "/usr/bin/defaults", "read", "-g", "AppleLocale")
	d.zh = strings.HasPrefix(strings.ToLower(locale), "zh")
	return d, nil
}

func runAlert(message string) {
	d := desktop{run: runCommand}
	d.exec("/", 5*minute, "/usr/bin/osascript", "-e", `on run argv
 display alert "BioGPT" message (item 1 of argv) as warning
end run`, message)
}

// Ordinary launches go straight to the workspace once ready. Only open the
// local progress page for first setup or when a stopped service needs time.
func (d *desktop) start() error {
	if err := d.verify(); err != nil {
		return err
	}
	lock, err := d.lock()
	if err != nil {
		return err
	}
	defer lock.Close()
	prior, err := d.load()
	if err != nil {
		return err
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer ln.Close()
	s := newSetup(d, ln.Addr().String())
	auto := prior != nil && prior.Ready && d.inApplications()
	if auto {
		s.begin("", true)
	}
	server := &http.Server{Handler: s, ReadHeaderTimeout: 5 * second, ReadTimeout: 8 * second, WriteTimeout: 8 * second, IdleTimeout: 12 * second, MaxHeaderBytes: 8192}
	defer server.Close()
	failed := make(chan error, 1)
	go func() { failed <- server.Serve(ln) }()
	started := time.Now()
	opened := false
	for {
		s.Lock()
		phase, activity, ready := s.state.Phase, s.last, s.state.URL
		s.Unlock()
		if !opened {
			if phase == "ready" {
				return d.open(ready)
			}
			if !auto || time.Since(started) > 2500*time.Millisecond || phase == "error" {
				if err = d.open("http://" + s.host + "/#" + s.key); err != nil {
					return err
				}
				opened = true
			}
		}
		if phase == "ready" && time.Since(activity) > 12*second {
			return nil
		}
		if phase != "busy" && time.Since(activity) > 3*minute {
			return nil
		}
		select {
		case err := <-failed:
			return err
		case <-time.After(180 * time.Millisecond):
		}
	}
}
