//go:build darwin || linux

package main

import (
	"bytes"
	"fmt"
	"regexp"
	"strings"
)

type progressKey struct{}

// Only recognized phase names, optional fixed component names, and percentages
// can reach the browser. Never expose Docker output or save raw build logs.
type buildProgress struct {
	d    *desktop
	buf  []byte
	skip bool
	last string
}

var piece = regexp.MustCompile(" BIOGPT_DOWNLOAD (codex\\.tgz|claude|torch|torchvision) (100|[1-9]?[0-9])%$")

// os/exec serializes writes when stdout and stderr have the same Writer.
func (p *buildProgress) Write(chunk []byte) (int, error) {
	size := len(chunk)
	for len(chunk) > 0 {
		i := bytes.IndexByte(chunk, '\n')
		end := i
		if end < 0 {
			end = len(chunk)
		}
		if len(p.buf)+end > 8192 {
			p.skip = true
		}
		if !p.skip {
			p.buf = append(p.buf, chunk[:end]...)
		}
		if i < 0 {
			break
		}
		if !p.skip {
			p.line(strings.TrimSpace(string(p.buf)))
		}
		chunk = chunk[i+1:]
		p.buf = p.buf[:0]
		p.skip = false
	}
	return size, nil
}

func (p *buildProgress) line(s string) {
	if !strings.HasPrefix(s, "#") {
		return
	}
	t := p.d.t
	var msg string
	switch {
	case strings.Contains(s, " BIOGPT_DOWNLOAD "):
		m := piece.FindStringSubmatch(s)
		if m == nil {
			return
		}
		name := map[string]string{"codex.tgz": "Codex", "claude": "Claude Code", "torch": "PyTorch", "torchvision": "Torchvision"}[m[1]]
		msg = fmt.Sprintf(t("正在下载 %s · %s%%", "Downloading %s · %s%%"), name, m[2])
	case strings.HasSuffix(s, " BIOGPT_SOURCE_RETRY apt"), strings.HasSuffix(s, " BIOGPT_SOURCE_RETRY pip"):
		msg = t("正在切换下载源，自动重试…", "Switching download sources and retrying…")
	case strings.Contains(s, " Collecting "), strings.Contains(s, " Downloading "), strings.Contains(s, " Using cached "):
		msg = t("正在准备 Python 依赖，大文件下载可能需要几分钟。", "Preparing Python packages. Large downloads may take several minutes.")
	case strings.Contains(s, " Installing collected packages:"), strings.Contains(s, " Building wheel for "):
		msg = t("正在安装 Python 依赖…", "Installing Python packages…")
	case strings.Contains(s, " Get:"), strings.Contains(s, " Unpacking "):
		msg = t("正在准备系统依赖和文档工具…", "Preparing system packages and document tools…")
	case strings.Contains(s, " exporting layers"):
		msg = t("正在将镜像保存到本机 Docker…", "Saving images to Docker on this Mac…")
	}
	if msg != "" && p.last != msg {
		p.last = msg
		p.d.report(3, msg)
	}
}
