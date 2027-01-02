package agents

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

type jsonlHistoryParser func(string, string, func(string, func(int, map[string]any)) error) parsedSessionMeta

// readJSONLHistoryPage reads only a bounded byte window from an append-only native
// JSONL transcript. Its continuation is a byte boundary plus a short content
// fingerprint; it never includes a local path or a vendor event/sequence value.
func readJSONLHistoryPage(path, sessionID string, req protocol.ReadHistoryRequest, parse jsonlHistoryParser) (protocol.ReadHistoryResponse, error) {
	f, err := os.Open(path)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	if !info.Mode().IsRegular() {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("native history source is not a regular file")
	}
	size := info.Size()
	prefixLength := min(int64(256), size)
	fingerprint, err := jsonlSourceFingerprint(f, prefixLength)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	end := size
	boundaryOffset := int64(0)
	boundaryOrdinal := int64(0)
	if req.SourceBeforeCursor != "" {
		cursorFingerprint, cursorPrefixLength, offset, ordinal, decodeErr := decodeJSONLSourceCursor(req.SourceBeforeCursor)
		if decodeErr != nil || cursorPrefixLength > size || offset > size {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation is invalid")
		}
		fingerprint, err = jsonlSourceFingerprint(f, cursorPrefixLength)
		if err != nil || cursorFingerprint != fingerprint {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation is invalid")
		}
		prefixLength = cursorPrefixLength
		boundaryOffset, boundaryOrdinal = offset, ordinal
		end = offset
		if ordinal > 0 {
			if offset > 0 {
				var previous [1]byte
				if _, err := f.ReadAt(previous[:], offset-1); err != nil || previous[0] != '\n' {
					return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation boundary is invalid")
				}
			}
			reader := bufio.NewReaderSize(io.NewSectionReader(f, offset, min(size-offset, maxHistoryPageBytes)), 32*1024)
			line, readErr := reader.ReadBytes('\n')
			if readErr != nil && !errors.Is(readErr, io.EOF) {
				return protocol.ReadHistoryResponse{}, readErr
			}
			end = offset + int64(len(line))
			if int64(len(line)) == maxHistoryPageBytes && line[len(line)-1] != '\n' {
				return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation line exceeds byte bound")
			}
		}
	}
	start := end - maxHistoryPageBytes
	if start < 0 {
		start = 0
	}
	window := make([]byte, int(end-start))
	if _, err := f.ReadAt(window, start); err != nil {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("native history source changed during read")
	}
	if start > 0 {
		var previous [1]byte
		if _, err := f.ReadAt(previous[:], start-1); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if previous[0] != '\n' {
			aligned := bytes.IndexByte(window, '\n')
			if aligned < 0 {
				return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
			}
			start += int64(aligned + 1)
			window = window[aligned+1:]
		}
	}
	legacyBoundary := req.SourceBeforeCursor == "" && (req.BeforeSeq > 0 || req.BeforeEventID != "")
	// Global legacy line numbers can only be recovered within this byte budget.
	if legacyBoundary && start > 0 {
		return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
	}

	lineStart := jsonlLastLinesStart(window, maxHistorySourceLines)
	if legacyBoundary {
		lineStart = 0
	}
	windowStart := start + int64(lineStart)
	window = window[lineStart:]
	lineOffsets := make(map[int]int64)
	lineNum := 0
	for pos := 0; pos < len(window); {
		lineNum++
		lineOffsets[lineNum] = windowStart + int64(pos)
		next := bytes.IndexByte(window[pos:], '\n')
		if next < 0 {
			break
		}
		pos += next + 1
	}
	readFn := func(_ string, fn func(int, map[string]any)) error {
		localLine := 0
		return decodeJSONLFromReader(bufio.NewReaderSize(bytes.NewReader(window), 64*1024), &localLine, fn)
	}
	events := parse(path, sessionID, readFn).events
	if legacyBoundary {
		eligible := events[:0]
		for _, ev := range events {
			if req.BeforeEventID == "" && ev.Seq < req.BeforeSeq {
				eligible = append(eligible, ev)
			}
		}
		events = eligible
	}
	eventOffsets := make([]int64, len(events))
	eventOrdinals := make([]int64, len(events))
	filtered := make([]protocol.TranscriptEvent, 0, len(events))
	filteredOffsets := make([]int64, 0, len(events))
	filteredOrdinals := make([]int64, 0, len(events))
	for i := range events {
		line := int(events[i].Seq / 1000)
		ordinal := events[i].Seq % 1000
		if offset, ok := lineOffsets[line]; ok {
			eventOffsets[i] = offset
			eventOrdinals[i] = ordinal
			events[i].EventID = deterministicEventID(sessionID, strconv.FormatInt(offset, 10), strconv.FormatInt(ordinal, 10), events[i].Kind)
			if req.SourceBeforeCursor != "" && offset == boundaryOffset && boundaryOrdinal > 0 && ordinal >= boundaryOrdinal {
				continue
			}
			filtered = append(filtered, events[i])
			filteredOffsets = append(filteredOffsets, offset)
			filteredOrdinals = append(filteredOrdinals, ordinal)
		}
	}
	events, eventOffsets, eventOrdinals = filtered, filteredOffsets, filteredOrdinals
	limit := req.Limit
	if limit < 1 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}
	truncated := len(events) > limit
	if truncated {
		events = events[len(events)-limit:]
		eventOffsets = eventOffsets[len(eventOffsets)-limit:]
		eventOrdinals = eventOrdinals[len(eventOrdinals)-limit:]
	}
	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	more := false
	continuationOffset := windowStart
	continuationOrdinal := int64(0)
	if len(events) > 0 {
		continuationOffset = eventOffsets[0]
		continuationOrdinal = eventOrdinals[0]
		more = truncated || windowStart > 0
	} else {
		more = windowStart > 0
	}
	quality := protocol.HistoryQualityComplete
	next := ""
	if more {
		quality = protocol.HistoryQualityExact
		next = encodeJSONLSourceCursor(fingerprint, prefixLength, continuationOffset, continuationOrdinal)
	}
	if legacyBoundary {
		quality = protocol.HistoryQualityPartial
		next = ""
	}
	return protocol.ReadHistoryResponse{
		SessionID:        sessionID,
		Events:           events,
		HasMore:          more,
		NextSourceCursor: next,
		HistoryQuality:   quality,
	}, nil
}

func jsonlSourceFingerprint(f *os.File, prefixLength int64) (string, error) {
	buf := make([]byte, int(prefixLength))
	if prefixLength > 0 {
		if _, err := f.ReadAt(buf, 0); err != nil && !errors.Is(err, io.EOF) {
			return "", err
		}
	}
	digest := sha256.Sum256(buf)
	return hex.EncodeToString(digest[:8]), nil
}

func jsonlLastLinesStart(data []byte, maxLines int) int {
	if maxLines <= 0 || len(data) == 0 {
		return 0
	}
	end := len(data)
	if data[end-1] == '\n' {
		end--
	}
	lineCount := 1
	for i := end - 1; i >= 0; i-- {
		if data[i] != '\n' {
			continue
		}
		lineCount++
		if lineCount > maxLines {
			return i + 1
		}
	}
	return 0
}

func encodeJSONLSourceCursor(fingerprint string, prefixLength, offset, ordinal int64) string {
	return "j1." + fingerprint + "." + strconv.FormatInt(prefixLength, 36) + "." + strconv.FormatInt(offset, 36) + "." + strconv.FormatInt(ordinal, 36)
}

func decodeJSONLSourceCursor(cursor string) (string, int64, int64, int64, error) {
	parts := strings.Split(cursor, ".")
	if len(parts) != 5 || parts[0] != "j1" || len(parts[1]) != 16 || len(parts[2]) == 0 || len(parts[3]) == 0 || len(parts[4]) == 0 || len(cursor) > 64 {
		return "", 0, 0, 0, fmt.Errorf("invalid native history cursor")
	}
	if _, err := hex.DecodeString(parts[1]); err != nil {
		return "", 0, 0, 0, fmt.Errorf("invalid native history fingerprint")
	}
	prefixLength, prefixErr := strconv.ParseInt(parts[2], 36, 64)
	offset, offsetErr := strconv.ParseInt(parts[3], 36, 64)
	ordinal, ordinalErr := strconv.ParseInt(parts[4], 36, 64)
	if prefixErr != nil || offsetErr != nil || ordinalErr != nil || prefixLength < 0 || prefixLength > 256 || offset < 0 || ordinal < 0 || ordinal > 999 {
		return "", 0, 0, 0, fmt.Errorf("invalid native history offset")
	}
	return parts[1], prefixLength, offset, ordinal, nil
}

func decodeJSONLFromReader(reader *bufio.Reader, lineNum *int, fn func(lineNum int, obj map[string]any)) error {
	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 0 {
			*lineNum++
			trimmed := bytes.TrimSpace(line)
			if len(trimmed) > 0 {
				var obj map[string]any
				if err := json.Unmarshal(trimmed, &obj); err == nil && obj != nil {
					fn(*lineNum, obj)
				}
			}
		}
		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				return nil
			}
			return readErr
		}
	}
}

func readJSONLPrefix(path string, maxBytes int64, fn func(int, map[string]any)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	line := 0
	return decodeJSONLFromReader(bufio.NewReaderSize(io.LimitReader(f, maxBytes), 32*1024), &line, fn)
}

func readJSONLLines(path string, fn func(lineNum int, obj map[string]any)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()

	reader := bufio.NewReaderSize(f, 64*1024)
	lineNum := 0
	return decodeJSONLFromReader(reader, &lineNum, fn)
}

func countNewlinesInRange(f *os.File, startOffset, endOffset int64) (int, error) {
	if endOffset <= startOffset {
		return 0, nil
	}
	if _, err := f.Seek(startOffset, io.SeekStart); err != nil {
		return 0, err
	}
	buf := make([]byte, 32*1024)
	remaining := endOffset - startOffset
	count := 0
	for remaining > 0 {
		toRead := int64(len(buf))
		if remaining < toRead {
			toRead = remaining
		}
		n, err := f.Read(buf[:toRead])
		if n > 0 {
			count += bytes.Count(buf[:n], []byte{'\n'})
			remaining -= int64(n)
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			return count, err
		}
		if n == 0 {
			break
		}
	}
	return count, nil
}

func readJSONLHeadTail(path string, headBytes, tailBytes int64, onLine func(idx int, obj map[string]any)) error {
	if onLine == nil {
		return nil
	}
	if headBytes < 0 {
		headBytes = 0
	}
	if tailBytes < 0 {
		tailBytes = 0
	}

	f, err := os.Open(path)
	if err != nil {
		return err
	}
	info, statErr := f.Stat()
	if statErr != nil {
		_ = f.Close()
		return statErr
	}
	size := info.Size()
	if size <= headBytes+tailBytes {
		_ = f.Close()
		return readJSONLLines(path, onLine)
	}
	defer f.Close()

	lineNum := 0
	var headEnd int64
	if headBytes > 0 {
		headBuf := make([]byte, headBytes)
		n, readErr := io.ReadFull(f, headBuf)
		if readErr != nil && !errors.Is(readErr, io.EOF) && !errors.Is(readErr, io.ErrUnexpectedEOF) {
			return readErr
		}
		headBuf = headBuf[:n]
		if lastNL := bytes.LastIndexByte(headBuf, '\n'); lastNL >= 0 {
			headEnd = int64(lastNL + 1)
			headSlice := headBuf[:headEnd]
			if err := decodeJSONLFromReader(bufio.NewReaderSize(bytes.NewReader(headSlice), 64*1024), &lineNum, onLine); err != nil {
				return err
			}
		}
	}

	if tailBytes > 0 {
		tailStart := size - tailBytes
		if tailStart <= headEnd {
			if _, err := f.Seek(headEnd, io.SeekStart); err != nil {
				return err
			}
			return decodeJSONLFromReader(bufio.NewReaderSize(f, 64*1024), &lineNum, onLine)
		}

		const maxMiddleNewlineScanBytes = 2 * 1024 * 1024
		if gap := tailStart - headEnd; gap <= maxMiddleNewlineScanBytes {
			skippedNewlines, cerr := countNewlinesInRange(f, headEnd, tailStart)
			if cerr != nil {
				return cerr
			}
			lineNum += skippedNewlines
		} else {
			// Skip scanning multi-megabyte middles solely to compute an approximate line number;
			// cold history pagination uses byte offsets instead of discovery sequence numbers.
			lineNum += int(gap/64) + 1
		}

		if _, err := f.Seek(tailStart, io.SeekStart); err != nil {
			return err
		}
		tailReader := bufio.NewReaderSize(f, 64*1024)
		// Skip through the first newline so a partial leading line is not decoded.
		skippedLine, err := tailReader.ReadBytes('\n')
		if len(skippedLine) > 0 && skippedLine[len(skippedLine)-1] == '\n' {
			lineNum++
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return err
		}
		if err := decodeJSONLFromReader(tailReader, &lineNum, onLine); err != nil {
			return err
		}
	}

	return nil
}
