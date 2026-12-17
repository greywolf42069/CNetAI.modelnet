package node

import (
	"context"
	"fmt"
	"time"

	pubsub "github.com/libp2p/go-libp2p-pubsub"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// Gossip is Gossipsub with StrictSign (TRANSPORT.md §1/§3): messages
// are signed by the originating PeerId and verified before
// forwarding. Topics join lazily via Topic().
//
// Validate-before-forward is real for /modelnet/1/have: the payload
// is a signed provider statement, verified (signature, expiry,
// schema) by the topic validator, and the statement's peer must be
// the message originator — a peer cannot gossip someone else's
// statement as its own hint. Other topics (jobs, epoch, challenges,
// manifest-announce) have no pinned payload schema yet, so they get
// size caps only; their validators land with their schemas (SPEC
// §3.3) and are listed as stubs in README. Per-topic rate limits and
// peer scoring are likewise follow-ups (TRANSPORT.md §6).
type Gossip struct {
	ps     *pubsub.PubSub
	topics map[string]*pubsub.Topic
}

const maxGossipMessageBytes = 64 * 1024 // statements cap at 64 KiB; others TBD with schema

func NewGossip(ctx context.Context, h host.Host) (*Gossip, error) {
	ps, err := pubsub.NewGossipSub(ctx, h,
		pubsub.WithMessageSignaturePolicy(pubsub.StrictSign),
		pubsub.WithMaxMessageSize(maxGossipMessageBytes),
	)
	if err != nil {
		return nil, fmt.Errorf("node: gossipsub: %w", err)
	}
	g := &Gossip{ps: ps, topics: map[string]*pubsub.Topic{}}
	// Validator must be registered before joining the topic.
	err = ps.RegisterTopicValidator(transport.TopicHave,
		func(_ context.Context, _ peer.ID, msg *pubsub.Message) pubsub.ValidationResult {
			return ValidateHaveMessage(msg.GetFrom(), msg.Data)
		})
	if err != nil {
		return nil, fmt.Errorf("node: have topic validator: %w", err)
	}
	return g, nil
}

// ValidateHaveMessage is the /modelnet/1/have admission check,
// factored out for unit tests: payload must be a provider statement
// envelope that verifies, originated by the statement's own peer.
func ValidateHaveMessage(from peer.ID, data []byte) pubsub.ValidationResult {
	stmt, err := statement.Verify(data, time.Time{})
	if err != nil {
		return pubsub.ValidationReject
	}
	if string(stmt.Peer) != string(from) {
		return pubsub.ValidationReject
	}
	return pubsub.ValidationAccept
}

// Topic joins (once) and returns a ModelNet topic handle.
func (g *Gossip) Topic(name string) (*pubsub.Topic, error) {
	if t, ok := g.topics[name]; ok {
		return t, nil
	}
	known := false
	for _, t := range transport.Topics {
		if t == name {
			known = true
		}
	}
	if !known {
		return nil, fmt.Errorf("node: unknown ModelNet topic %q", name)
	}
	t, err := g.ps.Join(name)
	if err != nil {
		return nil, err
	}
	g.topics[name] = t
	return t, nil
}

// PublishHave gossips a signed provider statement envelope on
// /modelnet/1/have. It verifies locally first — never gossip a
// statement our own validator would reject.
func (g *Gossip) PublishHave(ctx context.Context, envelope []byte) error {
	if _, err := statement.Verify(envelope, time.Time{}); err != nil {
		return err
	}
	t, err := g.Topic(transport.TopicHave)
	if err != nil {
		return err
	}
	return t.Publish(ctx, envelope)
}
