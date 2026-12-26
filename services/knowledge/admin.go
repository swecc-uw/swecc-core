package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

const (
	previewLength = 70
	minuteFormat  = "2006-01-02 15:04"
)

const adminUsage = `usage: knowledge admin <command>

  stats                         message and author counts per watched channel
  list                          most recent stored messages
       [--channel ID] [--author ID] [--limit N]
  show MESSAGE_ID               one stored message in full
  delete MESSAGE_ID             remove one stored message
  purge-author AUTHOR_ID --yes  remove every stored message by one author, and
                                turn away any posted until now that arrives later
  opt-outs                      members who opted out, most recent first
  channel-deleted CHANNEL_ID --yes
                                treat a channel or thread as deleted on Discord:
                                remove its messages and never store more from it`

// RunAdmin runs one admin command and returns what to print.
func RunAdmin(ctx context.Context, store MessageStore, arguments []string) (string, error) {
	if len(arguments) == 0 {
		return "", errors.New(adminUsage)
	}
	command, rest := arguments[0], arguments[1:]
	flags := flag.NewFlagSet(command, flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	channel := flags.Int64("channel", 0, "")
	author := flags.Int64("author", 0, "")
	limit := flags.Int("limit", 20, "")
	confirmed := flags.Bool("yes", false, "")
	positional, err := parseInterleaved(flags, rest)
	if err != nil {
		return "", fmt.Errorf("%w\n%s", err, adminUsage)
	}
	id := func() (int64, error) {
		if len(positional) != 1 {
			return 0, fmt.Errorf("%s takes one ID\n%s", command, adminUsage)
		}
		return strconv.ParseInt(positional[0], 10, 64)
	}

	switch command {
	case "stats":
		stats, err := store.Stats(ctx)
		return formatStats(stats), err
	case "list":
		var channelFilter *db.ChannelID
		var authorFilter *db.AuthorID
		if *channel != 0 {
			channelFilter = new(db.ChannelID(*channel))
		}
		if *author != 0 {
			authorFilter = new(db.AuthorID(*author))
		}
		messages, err := store.Recent(ctx, channelFilter, authorFilter, int32(*limit))
		return formatListing(messages), err
	case "show":
		messageID, err := id()
		if err != nil {
			return "", err
		}
		message, err := store.Get(ctx, db.MessageID(messageID))
		if err != nil || message == nil {
			return "not stored", err
		}
		return formatDetail(*message), nil
	case "delete":
		messageID, err := id()
		if err != nil {
			return "", err
		}
		deleted, err := store.Delete(ctx, db.MessageID(messageID))
		if deleted {
			return "deleted 1 message", err
		}
		return "not stored", err
	case "purge-author":
		authorID, err := id()
		if err != nil {
			return "", err
		}
		if !*confirmed {
			return "nothing removed: pass --yes to confirm", nil
		}
		removed, err := store.PurgeAuthor(ctx, db.AuthorID(authorID), time.Now())
		return fmt.Sprintf("deleted %d messages", removed), err
	case "channel-deleted":
		channelID, err := id()
		if err != nil {
			return "", err
		}
		if !*confirmed {
			return "nothing removed: pass --yes to confirm", nil
		}
		removed, err := store.DeleteChannel(ctx, db.ChannelID(channelID))
		return fmt.Sprintf("deleted %d messages", removed), err
	case "opt-outs":
		optOuts, err := store.OptOuts(ctx)
		return formatOptOuts(optOuts), err
	}
	return "", fmt.Errorf("unknown command %q\n%s", command, adminUsage)
}

// parseInterleaved lets flags come before or after positional arguments,
// which the flag package alone does not.
func parseInterleaved(flags *flag.FlagSet, arguments []string) ([]string, error) {
	var positional []string
	for {
		if err := flags.Parse(arguments); err != nil {
			return nil, err
		}
		if flags.NArg() == 0 {
			return positional, nil
		}
		positional = append(positional, flags.Arg(0))
		arguments = flags.Args()[1:]
	}
}

func formatStats(stats []db.ChannelStatsRow) string {
	if len(stats) == 0 {
		return "no messages stored"
	}
	lines := []string{fmt.Sprintf("%-22s%10s%9s  newest", "channel", "messages", "authors")}
	var total int64
	for _, row := range stats {
		lines = append(lines, fmt.Sprintf("%-22d%10d%9d  %s",
			row.ChannelID, row.Messages, row.Authors, row.Newest.UTC().Format(minuteFormat)))
		total += row.Messages
	}
	lines = append(lines, fmt.Sprintf("%-22s%10d", "total", total))
	return strings.Join(lines, "\n")
}

func formatListing(messages []db.KnowledgeMessage) string {
	if len(messages) == 0 {
		return "no messages stored"
	}
	lines := []string{fmt.Sprintf("%-18s%-21s%-10s%s", "posted", "message", "author", "text")}
	for _, message := range messages {
		lines = append(lines, fmt.Sprintf("%s  %-21d%-10d%s",
			message.CreatedAt.UTC().Format(minuteFormat), message.MessageID, message.AuthorID,
			preview(message.Content)))
	}
	return strings.Join(lines, "\n")
}

func formatOptOuts(optOuts []db.KnowledgeOptOut) string {
	if len(optOuts) == 0 {
		return "no members have opted out"
	}
	lines := []string{fmt.Sprintf("%-18s%s", "opted out", "author")}
	for _, row := range optOuts {
		lines = append(lines, fmt.Sprintf("%s  %d", row.OptedOutAt.UTC().Format(minuteFormat), row.AuthorID))
	}
	return strings.Join(lines, "\n")
}

func formatDetail(message db.KnowledgeMessage) string {
	var lines []string
	field := func(label string, value any) {
		lines = append(lines, fmt.Sprintf("%-16s%v", label, value))
	}
	field("message", message.MessageID)
	field("channel", message.ChannelID)
	if message.ParentChannelID != nil {
		field("parent channel", *message.ParentChannelID)
	}
	if message.ReplyToID != nil {
		field("reply to", *message.ReplyToID)
	}
	field("author", message.AuthorID)
	field("posted", message.CreatedAt.UTC().Format(time.RFC3339))
	if message.EditedAt != nil {
		field("edited", message.EditedAt.UTC().Format(time.RFC3339))
	}
	field("stored", message.StoredAt.UTC().Format(time.RFC3339))
	return strings.Join(lines, "\n") + "\n\n" + message.Content
}

// preview flattens a message to one line of at most previewLength characters.
func preview(content string) string {
	flat := []rune(strings.Join(strings.Fields(content), " "))
	if len(flat) <= previewLength {
		return string(flat)
	}
	return string(flat[:previewLength-1]) + "…"
}
