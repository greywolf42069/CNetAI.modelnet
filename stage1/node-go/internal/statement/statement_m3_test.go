package statement

import (
	"bytes"
	"math"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
)

// LOW: sub-second TTL must not mint a statement Verify rejects.
func TestBuildSubSecondTTLConsistent(t *testing.T) {
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	now := time.Unix(1700000000, 0)
	for _, ttl := range []time.Duration{time.Millisecond, 500 * time.Millisecond, 1500 * time.Millisecond} {
		env, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1, ttl, now)
		if err != nil {
			t.Fatalf("ttl %v: build: %v", ttl, err)
		}
		stmt, err := Verify(env, now)
		if err != nil {
			t.Fatalf("ttl %v: own Verify rejects Build output: %v", ttl, err)
		}
		if stmt.Expires <= stmt.Issued {
			t.Fatalf("ttl %v: expires %d <= issued %d", ttl, stmt.Expires, stmt.Issued)
		}
	}
	// Rounded-up TTL still respects the 24h cap.
	if _, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1,
		RecordTTLSeconds*time.Second+time.Millisecond, now); err == nil {
		t.Fatal("ttl rounding past 24h cap accepted")
	}
	if _, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1, 0, now); err == nil {
		t.Fatal("zero ttl accepted")
	}
}

// Gate LOW: max-duration TTL must not wrap the round-up arithmetic
// and mint a statement Verify rejects. Out-of-cap ttls are rejected
// before any arithmetic; the exact cap builds and verifies.
func TestBuildMaxDurationTTLAlwaysVerifies(t *testing.T) {
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	now := time.Unix(1700000000, 0)
	for _, ttl := range []time.Duration{
		math.MaxInt64, // the audit probe: wrapped the round-up
		math.MaxInt64 - 1,
		math.MinInt64,
		-1,
		RecordTTLSeconds*time.Second + time.Nanosecond,
		RecordTTLSeconds*time.Second + time.Second,
		365 * 24 * time.Hour,
	} {
		if env, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1, ttl, now); err == nil {
			stmt, verr := Verify(env, now)
			t.Fatalf("ttl %v: Build accepted out-of-cap ttl (verify err=%v stmt=%+v)", ttl, verr, stmt)
		}
	}
	// Exact cap and just under it build and verify, window == cap.
	for _, ttl := range []time.Duration{
		RecordTTLSeconds * time.Second,
		RecordTTLSeconds*time.Second - time.Nanosecond,
		time.Nanosecond,
	} {
		env, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1, ttl, now)
		if err != nil {
			t.Fatalf("ttl %v: build: %v", ttl, err)
		}
		stmt, err := Verify(env, now)
		if err != nil {
			t.Fatalf("ttl %v: own Verify rejects Build output: %v", ttl, err)
		}
		if stmt.Expires-stmt.Issued < 1 || stmt.Expires-stmt.Issued > RecordTTLSeconds {
			t.Fatalf("ttl %v: window %d out of [1,%d]", ttl, stmt.Expires-stmt.Issued, RecordTTLSeconds)
		}
	}
	// Pre-epoch issued is rejected, not wrapped into a future-dated
	// statement Verify would refuse.
	if _, err := Build(id, artifact, []Range{{0, 0, 1}}, nil, nil, 1, time.Hour, time.Unix(-1, 0)); err == nil {
		t.Fatal("pre-epoch issued accepted")
	}
}

// M3: Keys()/KeyCount() must not truncate for directly-constructed
// structs that bypass Verify.
func TestKeysGuardDirectlyConstructed(t *testing.T) {
	artifact := bytes.Repeat([]byte{0xab}, 32)
	for _, stmt := range []*Statement{
		{Artifact: artifact, Ranges: []Range{{File: 1 << 32, Lo: 0, Hi: 1}}},
		{Artifact: artifact, Ranges: []Range{{File: 0, Lo: 0, Hi: 1 << 63}}},
		{Artifact: artifact, Ranges: []Range{{File: 0, Lo: 5, Hi: 5}}},
		{Artifact: []byte{1, 2, 3}, Ranges: []Range{{File: 0, Lo: 0, Hi: 1}}},
		{Artifact: artifact, Ranges: []Range{{File: MaxFilesPerArtifact, Lo: 0, Hi: 1}}},
	} {
		if _, err := stmt.Keys(); err == nil {
			t.Fatalf("Keys accepted out-of-bounds statement %+v", stmt.Ranges)
		}
		if got := stmt.KeyCount(); got <= MaxRecordsPerPeer {
			t.Fatalf("KeyCount = %d for out-of-bounds statement, want over-cap sentinel", got)
		}
	}
	// Sane directly-constructed statement still works.
	ok := &Statement{Artifact: artifact, Ranges: []Range{{File: 0, Lo: 0, Hi: 1}}}
	keys, err := ok.Keys()
	if err != nil || len(keys) != 2 || ok.KeyCount() != 2 {
		t.Fatalf("sane statement: keys=%d count=%d err=%v", len(keys), ok.KeyCount(), err)
	}
}

// Gate LOW (round 3): Build must not mint a statement its own
// Verify rejects for an invalid-UTF-8 addr (the audit probe
// "/\xff\xfe" built, then failed Verify as malformed CBOR text).
func TestBuildInvalidUTF8AddrRejected(t *testing.T) {
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	now := time.Unix(1700000000, 0)
	for _, addr := range []string{"/\xff\xfe", "/ip4/127.0.0.1/tcp/\xff", "/\xc3\x28"} {
		if env, err := Build(id, artifact, []Range{{0, 0, 1}},
			[]string{addr}, nil, 1, time.Hour, now); err == nil {
			_, verr := Verify(env, now)
			t.Fatalf("addr %q: Build accepted invalid UTF-8 (verify err=%v)", addr, verr)
		}
	}
	// Valid UTF-8 (incl. multi-byte) still builds and verifies.
	env, err := Build(id, artifact, []Range{{0, 0, 1}},
		[]string{"/dns4/exämple.com/tcp/4001"}, nil, 1, time.Hour, now)
	if err != nil {
		t.Fatalf("valid UTF-8 addr refused: %v", err)
	}
	if _, err := Verify(env, now); err != nil {
		t.Fatalf("own Verify rejects valid UTF-8 addr statement: %v", err)
	}
}
