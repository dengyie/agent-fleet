package api

import (
	"compress/gzip"
	"io"
	"net/http"
	"strings"
	"sync"
)

const gzipMinBytes = 1024

var gzipWriterPool = sync.Pool{
	New: func() any {
		w, _ := gzip.NewWriterLevel(io.Discard, gzip.BestSpeed)
		return w
	},
}

func shouldBypassGzip(r *http.Request) bool {
	if r.Method == http.MethodHead {
		return true
	}
	if r.Header.Get("Upgrade") != "" {
		return true
	}
	if !acceptsGzip(r.Header.Get("Accept-Encoding")) {
		return true
	}
	p := r.URL.Path
	if p == "/api/v1/stream" || p == "/api/v1/node/ws" {
		return true
	}
	if strings.HasSuffix(p, "/binary") || strings.HasSuffix(p, "/download") {
		return true
	}
	return false
}

func acceptsGzip(header string) bool {
	if header == "" {
		return false
	}
	for _, part := range strings.Split(header, ",") {
		part = strings.TrimSpace(part)
		name, params, _ := strings.Cut(part, ";")
		if !strings.EqualFold(strings.TrimSpace(name), "gzip") {
			continue
		}
		if strings.Contains(strings.ToLower(params), "q=0") && !strings.Contains(strings.ToLower(params), "q=0.") {
			return false
		}
		return true
	}
	return false
}

func isCompressibleContentType(ct string) bool {
	if ct == "" {
		return true
	}
	ct = strings.ToLower(strings.TrimSpace(ct))
	if semi := strings.IndexByte(ct, ';'); semi >= 0 {
		ct = strings.TrimSpace(ct[:semi])
	}
	if ct == "text/event-stream" || ct == "application/octet-stream" || ct == "application/gzip" || ct == "application/zip" {
		return false
	}
	if strings.HasPrefix(ct, "image/") && ct != "image/svg+xml" {
		return false
	}
	if strings.HasPrefix(ct, "video/") || strings.HasPrefix(ct, "audio/") {
		return false
	}
	return true
}

func addVaryAcceptEncoding(h http.Header) {
	for _, v := range h.Values("Vary") {
		for _, tok := range strings.Split(v, ",") {
			if strings.EqualFold(strings.TrimSpace(tok), "Accept-Encoding") {
				return
			}
		}
	}
	h.Add("Vary", "Accept-Encoding")
}

type gzipResponseWriter struct {
	w           http.ResponseWriter
	status      int
	wroteHdr    bool
	decided     bool
	useGzip     bool
	gz          *gzip.Writer
	buf         []byte
	passthrough bool
}

func (g *gzipResponseWriter) Header() http.Header {
	return g.w.Header()
}

func (g *gzipResponseWriter) Unwrap() http.ResponseWriter {
	return g.w
}

func (g *gzipResponseWriter) WriteHeader(code int) {
	if g.wroteHdr {
		return
	}
	g.status = code
	g.wroteHdr = true
	if code < 200 || code == http.StatusNoContent || code == http.StatusNotModified || g.w.Header().Get("Content-Encoding") != "" {
		g.decided = true
		g.passthrough = true
		g.w.WriteHeader(code)
		return
	}
	if !isCompressibleContentType(g.w.Header().Get("Content-Type")) {
		g.decided = true
		g.passthrough = true
		g.w.WriteHeader(code)
		return
	}
	addVaryAcceptEncoding(g.w.Header())
}

func (g *gzipResponseWriter) startGzip() {
	g.decided = true
	g.useGzip = true
	h := g.w.Header()
	h.Set("Content-Encoding", "gzip")
	h.Del("Content-Length")
	if !g.wroteHdr {
		g.status = http.StatusOK
		g.wroteHdr = true
	}
	g.w.WriteHeader(g.status)
	gz := gzipWriterPool.Get().(*gzip.Writer)
	gz.Reset(g.w)
	g.gz = gz
}

func (g *gzipResponseWriter) startPlain() {
	g.decided = true
	g.passthrough = true
	if !g.wroteHdr {
		g.status = http.StatusOK
		g.wroteHdr = true
	}
	g.w.WriteHeader(g.status)
}

func (g *gzipResponseWriter) Write(p []byte) (int, error) {
	if len(p) == 0 {
		return 0, nil
	}
	if !g.wroteHdr {
		g.WriteHeader(http.StatusOK)
	}
	if g.passthrough {
		return g.w.Write(p)
	}
	if g.useGzip {
		return g.gz.Write(p)
	}
	if len(g.buf)+len(p) < gzipMinBytes {
		g.buf = append(g.buf, p...)
		return len(p), nil
	}
	g.startGzip()
	if len(g.buf) > 0 {
		if _, err := g.gz.Write(g.buf); err != nil {
			g.buf = nil
			return 0, err
		}
		g.buf = nil
	}
	return g.gz.Write(p)
}

func (g *gzipResponseWriter) Flush() {
	if !g.decided {
		g.startPlain()
		if len(g.buf) > 0 {
			_, _ = g.w.Write(g.buf)
			g.buf = nil
		}
	}
	if g.useGzip && g.gz != nil {
		_ = g.gz.Flush()
	}
	if f, ok := g.w.(http.Flusher); ok {
		f.Flush()
	}
}

func (g *gzipResponseWriter) finish() {
	if g.useGzip && g.gz != nil {
		_ = g.gz.Close()
		g.gz.Reset(io.Discard)
		gzipWriterPool.Put(g.gz)
		g.gz = nil
		return
	}
	if !g.decided {
		if g.wroteHdr {
			g.startPlain()
		}
		if len(g.buf) > 0 {
			_, _ = g.w.Write(g.buf)
			g.buf = nil
		}
	}
}

func serveWithGzip(w http.ResponseWriter, r *http.Request, next http.Handler) {
	if shouldBypassGzip(r) {
		next.ServeHTTP(w, r)
		return
	}
	gw := &gzipResponseWriter{w: w, status: http.StatusOK}
	defer gw.finish()
	next.ServeHTTP(gw, r)
}
