package main

import (
	"context"
	"fmt"
)

// CaptureService applies one event and describes what happened, in the same
// words the Python service logs.
type CaptureService struct {
	Policy CapturePolicy
	Store  MessageStore
}

func (c CaptureService) Handle(ctx context.Context, event Event) (string, error) {
	switch e := event.(type) {
	case MessageCreated:
		return c.create(ctx, e)
	case MessageEdited:
		edited, err := c.Store.Edit(ctx, e)
		return either(edited, "edited", "edit_ignored"), err
	case MessageDeleted:
		deleted, err := c.Store.Delete(ctx, e.MessageID)
		return either(deleted, "deleted", "delete_ignored"), err
	case MemberOptedOut:
		removed, err := c.Store.OptOut(ctx, e.AuthorID, e.RequestedAt)
		return fmt.Sprintf("opted_out, removed %d messages", removed), err
	case MemberOptedIn:
		result, err := c.Store.OptIn(ctx, e.AuthorID, e.RequestedAt, c.Policy.OptInWait)
		return string(result), err
	case MemberLeft:
		removed, err := c.Store.DeleteByAuthor(ctx, e.AuthorID)
		return fmt.Sprintf("left_server, removed %d messages", removed), err
	}
	return "", fmt.Errorf("no handler for %T", event)
}

func (c CaptureService) create(ctx context.Context, event MessageCreated) (string, error) {
	if verdict := c.Policy.Judge(event); verdict != Eligible {
		return fmt.Sprintf("skipped (%s)", verdict), nil
	}
	optedOut, err := c.Store.IsOptedOut(ctx, event.AuthorID)
	if err != nil {
		return "", err
	}
	if optedOut {
		return fmt.Sprintf("skipped (%s)", AuthorOptedOut), nil
	}
	stored, err := c.Store.Insert(ctx, event)
	return either(stored, "stored", "already_stored"), err
}

func either(condition bool, yes, no string) string {
	if condition {
		return yes
	}
	return no
}
