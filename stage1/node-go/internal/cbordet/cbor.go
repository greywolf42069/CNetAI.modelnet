// Package cbordet is the deterministic-CBOR subset pinned by
// stage1/protocol/cbor_det.py (RFC 8949 core deterministic encoding):
// unsigned ints, byte strings, text strings, arrays, and maps with text
// keys. No negative ints, floats, tags, or indefinite-length items —
// anything outside the subset is refused, fail-closed, so Go-built
// records are byte-identical to the Python prototype's.
package cbordet

import (
	"bytes"
	"errors"
	"fmt"
	"sort"
	"unicode/utf8"
)

var ErrMalformed = errors.New("cbordet: malformed or out-of-subset CBOR")

// Value is one of: uint64, []byte, string, []any, map[string]any.
// (int/int64 inputs are accepted by Encode if >= 0.)
type Value = any

func encodeHead(buf *bytes.Buffer, major byte, v uint64) {
	base := major << 5
	switch {
	case v < 24:
		buf.WriteByte(base | byte(v))
	case v < 1<<8:
		buf.WriteByte(base | 24)
		buf.WriteByte(byte(v))
	case v < 1<<16:
		buf.WriteByte(base | 25)
		buf.Write([]byte{byte(v >> 8), byte(v)})
	case v < 1<<32:
		buf.WriteByte(base | 26)
		for s := 24; s >= 0; s -= 8 {
			buf.WriteByte(byte(v >> s))
		}
	default:
		buf.WriteByte(base | 27)
		for s := 56; s >= 0; s -= 8 {
			buf.WriteByte(byte(v >> s))
		}
	}
}

// Encode renders v in deterministic CBOR. Map keys sort by encoded
// length, then bytewise on the encoded key (RFC 8949 §4.2.1).
func Encode(v Value) ([]byte, error) {
	var buf bytes.Buffer
	if err := encodeInto(&buf, v); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func encodeInto(buf *bytes.Buffer, v Value) error {
	switch x := v.(type) {
	case uint64:
		encodeHead(buf, 0, x)
	case uint:
		encodeHead(buf, 0, uint64(x))
	case int:
		if x < 0 {
			return fmt.Errorf("%w: negative int", ErrMalformed)
		}
		encodeHead(buf, 0, uint64(x))
	case int64:
		if x < 0 {
			return fmt.Errorf("%w: negative int", ErrMalformed)
		}
		encodeHead(buf, 0, uint64(x))
	case []byte:
		encodeHead(buf, 2, uint64(len(x)))
		buf.Write(x)
	case string:
		encodeHead(buf, 3, uint64(len(x)))
		buf.WriteString(x)
	case []any:
		encodeHead(buf, 4, uint64(len(x)))
		for _, item := range x {
			if err := encodeInto(buf, item); err != nil {
				return err
			}
		}
	case map[string]any:
		type kv struct {
			encKey []byte
			key    string
		}
		keys := make([]kv, 0, len(x))
		for k := range x {
			ek, err := Encode(k)
			if err != nil {
				return err
			}
			keys = append(keys, kv{ek, k})
		}
		sort.Slice(keys, func(i, j int) bool {
			if len(keys[i].encKey) != len(keys[j].encKey) {
				return len(keys[i].encKey) < len(keys[j].encKey)
			}
			return bytes.Compare(keys[i].encKey, keys[j].encKey) < 0
		})
		encodeHead(buf, 5, uint64(len(x)))
		for _, k := range keys {
			buf.Write(k.encKey)
			if err := encodeInto(buf, x[k.key]); err != nil {
				return err
			}
		}
	default:
		return fmt.Errorf("%w: unsupported type %T", ErrMalformed, v)
	}
	return nil
}

// Decode parses exactly one CBOR item and refuses trailing bytes,
// duplicate map keys, non-text map keys, out-of-subset majors,
// non-canonical heads (overlong int/length encodings), and
// non-canonical map-key order (M1: deterministic is a decoder
// property too — one value, one byte form, matching cbor_det.py).
// Integers decode as uint64; byte strings as []byte (copied).
func Decode(data []byte) (Value, error) {
	v, end, err := decodeAt(data, 0, 0)
	if err != nil {
		return nil, err
	}
	if end != len(data) {
		return nil, fmt.Errorf("%w: trailing bytes", ErrMalformed)
	}
	return v, nil
}

const maxDepth = 64 // statements nest ~4 deep; refuse pathological input

func decodeAt(data []byte, pos, depth int) (Value, int, error) {
	if depth > maxDepth {
		return nil, 0, fmt.Errorf("%w: nesting too deep", ErrMalformed)
	}
	if pos >= len(data) {
		return nil, 0, fmt.Errorf("%w: truncated", ErrMalformed)
	}
	ib := data[pos]
	pos++
	major, info := ib>>5, ib&0x1f
	var val uint64
	switch {
	case info < 24:
		val = uint64(info)
	case info == 24:
		if pos+1 > len(data) {
			return nil, 0, fmt.Errorf("%w: truncated head", ErrMalformed)
		}
		val = uint64(data[pos])
		pos++
		if val < 24 { // canonical head: must not fit the inline form
			return nil, 0, fmt.Errorf("%w: non-canonical head (overlong)", ErrMalformed)
		}
	case info == 25, info == 26, info == 27:
		n := 2 << (info - 25) // 2, 4, 8 bytes
		if pos+n > len(data) {
			return nil, 0, fmt.Errorf("%w: truncated head", ErrMalformed)
		}
		for i := 0; i < n; i++ {
			val = val<<8 | uint64(data[pos+i])
		}
		pos += n
		// Canonical head: the value must not fit a shorter encoding.
		if val < [...]uint64{1 << 8, 1 << 16, 1 << 32}[info-25] {
			return nil, 0, fmt.Errorf("%w: non-canonical head (overlong)", ErrMalformed)
		}
	default: // 28-31: reserved / indefinite-length
		return nil, 0, fmt.Errorf("%w: reserved additional info", ErrMalformed)
	}
	switch major {
	case 0:
		return val, pos, nil
	case 2, 3:
		if val > uint64(len(data)-pos) {
			return nil, 0, fmt.Errorf("%w: truncated string", ErrMalformed)
		}
		end := pos + int(val)
		if major == 2 {
			return append([]byte(nil), data[pos:end]...), end, nil
		}
		s := string(data[pos:end])
		if !utf8.ValidString(s) {
			return nil, 0, fmt.Errorf("%w: invalid utf-8 text", ErrMalformed)
		}
		return s, end, nil
	case 4:
		if val > uint64(len(data)) { // each item costs >= 1 byte
			return nil, 0, fmt.Errorf("%w: array length implausible", ErrMalformed)
		}
		out := make([]any, 0, val)
		for i := uint64(0); i < val; i++ {
			item, next, err := decodeAt(data, pos, depth+1)
			if err != nil {
				return nil, 0, err
			}
			out = append(out, item)
			pos = next
		}
		return out, pos, nil
	case 5:
		if val > uint64(len(data)) {
			return nil, 0, fmt.Errorf("%w: map length implausible", ErrMalformed)
		}
		out := make(map[string]any, val)
		var prevKeyEnc []byte
		for i := uint64(0); i < val; i++ {
			keyStart := pos
			k, next, err := decodeAt(data, pos, depth+1)
			if err != nil {
				return nil, 0, err
			}
			pos = next
			ks, ok := k.(string)
			if !ok {
				return nil, 0, fmt.Errorf("%w: non-text map key", ErrMalformed)
			}
			// Canonical key order: strictly increasing by (encoded
			// length, encoded bytes) — duplicates fail this too.
			keyEnc := data[keyStart:pos]
			if prevKeyEnc != nil &&
				(len(keyEnc) < len(prevKeyEnc) ||
					(len(keyEnc) == len(prevKeyEnc) &&
						bytes.Compare(keyEnc, prevKeyEnc) <= 0)) {
				return nil, 0, fmt.Errorf("%w: map keys not in canonical order", ErrMalformed)
			}
			prevKeyEnc = keyEnc
			if _, dup := out[ks]; dup {
				return nil, 0, fmt.Errorf("%w: duplicate map key", ErrMalformed)
			}
			v, next2, err := decodeAt(data, pos, depth+1)
			if err != nil {
				return nil, 0, err
			}
			pos = next2
			out[ks] = v
		}
		return out, pos, nil
	default: // 1 (negative), 6 (tag), 7 (float/simple): out of subset
		return nil, 0, fmt.Errorf("%w: major type %d out of subset", ErrMalformed, major)
	}
}
