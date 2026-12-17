package cbordet

import (
	"bytes"
	"testing"
)

// M1 regression: hostile input is refused cleanly — deep nesting,
// non-canonical (overlong) heads, non-canonical map-key order,
// duplicate keys, non-text keys, truncated heads. Deterministic is a
// decoder property: one value, one byte form (matching cbor_det.py).
func TestDecodeRejectsHostileAndNonCanonical(t *testing.T) {
	deep := append(bytes.Repeat([]byte{0x81}, 5000), 0x00)
	cases := map[string][]byte{
		"deep nesting":    deep,
		"array map key":   {0xa1, 0x81, 0x01, 0x02},
		"overlong int":    {0x18, 0x05},
		"overlong length": {0x58, 0x01, 0x00},
		"overlong head8":  {0x1b, 0, 0, 0, 0, 0, 0, 0x01, 0x00},
		"bad key order":   {0xa2, 0x61, 'b', 0x01, 0x61, 'a', 0x02},
		"duplicate key":   {0xa2, 0x61, 'a', 0x01, 0x61, 'a', 0x02},
		"truncated head":  {0x18},
		"truncated head8": {0x1b, 0x00, 0x01},
	}
	for name, blob := range cases {
		if _, err := Decode(blob); err == nil {
			t.Fatalf("%s accepted", name)
		}
	}
	// Canonical forms still decode, incl. nesting at the cap.
	if _, err := Decode([]byte{0xa2, 0x61, 'a', 0x01, 0x61, 'b', 0x02}); err != nil {
		t.Fatalf("canonical map refused: %v", err)
	}
	atCap := append(bytes.Repeat([]byte{0x81}, maxDepth), 0x00)
	if _, err := Decode(atCap); err != nil {
		t.Fatalf("nesting at cap refused: %v", err)
	}
}
