package main

import (
	"context"
	"fmt"
)

// Outcome says what applying one event did. It is logged and never sent anywhere.
type Outcome interface {
	String() string
}

type Applied string

const (
	Stored         Applied = "stored"
	AlreadyStored  Applied = "already_stored"
	Edited         Applied = "edited"
	EditIgnored    Applied = "edit_ignored"
	Deleted        Applied = "deleted"
	DeleteIgnored  Applied = "delete_ignored"
	OptInApplied   Applied = "opted_in"
	OptInIgnored   Applied = "opt_in_ignored"
	OptInTooSoon   Applied = "opt_in_too_soon"
	Checkpointed   Applied = "checkpointed"
	OptInOutdated  Applied = "opt_in_outdated"
	Unblocked      Applied = "unblocked"
	UnblockIgnored Applied = "unblock_ignored"
)

func (a Applied) String() string { return string(a) }

type Skipped struct {
	Verdict Verdict
}

func (s Skipped) String() string { return fmt.Sprintf("skipped (%s)", s.Verdict) }

type PurgeReason string

const (
	PurgedOptedOut   PurgeReason = "opted_out"
	PurgedLeftServer PurgeReason = "left_server"
	PurgedBlocked    PurgeReason = "blocked"
)

type Purged struct {
	Reason   PurgeReason
	Messages int64
}

func (p Purged) String() string {
	return fmt.Sprintf("%s, removed %d messages", p.Reason, p.Messages)
}

type CaptureService struct {
	Policy CapturePolicy
	Store  MessageStore
}

func (c CaptureService) Handle(ctx context.Context, event Event) (Outcome, error) {
	switch e := event.(type) {
	case MessageCreated:
		return c.create(ctx, e)
	case MessageEdited:
		edited, err := c.Store.Edit(ctx, e)
		return either(edited, Edited, EditIgnored), err
	case MessageDeleted:
		deleted, err := c.Store.Delete(ctx, e.MessageID)
		return either(deleted, Deleted, DeleteIgnored), err
	case ChannelDeleted:
		removed, err := c.Store.DeleteChannel(ctx, e.ChannelID)
		return Purged{PurgedWithChannel, removed}, err
	case MemberOptedOut:
		removed, err := c.Store.OptOut(ctx, e.AuthorID, e.RequestedAt)
		return Purged{PurgedOptedOut, removed}, err
	case MemberOptedIn:
		result, err := c.Store.OptIn(ctx, e.AuthorID, e.RequestedAt, c.Policy.OptInWait)
		return optInOutcomes[result], err
	case MemberLeft:
		removed, err := c.Store.Leave(ctx, e.AuthorID, e.LeftAt)
		return Purged{PurgedLeftServer, removed}, err
	case MemberBlocked:
		removed, err := c.Store.Block(ctx, e.AuthorID, e.BlockedBy, e.RequestedAt)
		return Purged{PurgedBlocked, removed}, err
	case MemberUnblocked:
		lifted, err := c.Store.Unblock(ctx, e.AuthorID, e.RequestedAt)
		return either(lifted, Unblocked, UnblockIgnored), err
	case BackfillCheckpoint:
		if !c.Policy.Watches(e.ChannelID, e.ParentChannelID) {
			return Skipped{ChannelNotWatched}, nil
		}
		return Checkpointed, c.Store.SaveBackfillProgress(ctx, e)
	}
	return nil, fmt.Errorf("no handler for %T", event)
}

var optInOutcomes = map[OptInResult]Applied{
	OptedIn:     OptInApplied,
	NotOptedOut: OptInIgnored,
	TooSoon:     OptInTooSoon,
	Outdated:    OptInOutdated,
}

func (c CaptureService) create(ctx context.Context, event MessageCreated) (Outcome, error) {
	if verdict := c.Policy.Judge(event); verdict != Eligible {
		return Skipped{verdict}, nil
	}
	result, err := c.Store.InsertUnlessRemoved(ctx, event)
	return insertOutcomes[result], err
}

var insertOutcomes = map[InsertResult]Outcome{
	Inserted:                    Stored,
	AlreadyPresent:              AlreadyStored,
	AuthorHasOptedOut:           Skipped{AuthorOptedOut},
	PostedBeforeAuthorWasPurged: Skipped{PostedBeforePurge},
	MessageWithheld:             Skipped{RemovedBeforeArrival},
	ChannelIsDeleted:            Skipped{InDeletedChannel},
	AuthorIsBlocked:             Skipped{AuthorBlocked},
}

func either(condition bool, yes, no Applied) Applied {
	if condition {
		return yes
	}
	return no
}
