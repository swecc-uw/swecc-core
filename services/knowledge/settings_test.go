package main

import (
	"testing"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

func TestCaptureIsOffUntilChannelsAreConfigured(t *testing.T) {
	t.Setenv("KNOWLEDGE_CHANNEL_IDS", "")
	settings, err := LoadSettings()
	if err != nil {
		t.Fatal(err)
	}
	expect(t, "verdict", settings.Policy.Judge(created()), ChannelNotWatched)
}

func TestChannelIDsAreReadAsACommaSeparatedList(t *testing.T) {
	t.Setenv("KNOWLEDGE_CHANNEL_IDS", "88421, 101010101,")
	settings, err := LoadSettings()
	if err != nil {
		t.Fatal(err)
	}
	expect(t, "channel count", len(settings.Policy.WatchedChannels), 2)
	for _, id := range []db.ChannelID{88421, 101010101} {
		if _, watched := settings.Policy.WatchedChannels[id]; !watched {
			t.Errorf("channel %d is not watched", id)
		}
	}
}

func TestSettingsThatAreNotNumbersStopTheService(t *testing.T) {
	for _, key := range []string{"KNOWLEDGE_CHANNEL_IDS", "KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", "KNOWLEDGE_OPT_IN_WAIT_HOURS"} {
		t.Run(key, func(t *testing.T) {
			t.Setenv(key, "soon")
			if _, err := LoadSettings(); err == nil {
				t.Error("accepted")
			}
		})
	}
}

func TestPasswordsWithSpecialCharactersSurviveTheURLs(t *testing.T) {
	t.Setenv("DB_PASSWORD", "p@ss/w:rd?")
	t.Setenv("KNOWLEDGE_RABBIT_PASS", "p@ss/w:rd?")
	t.Setenv("RABBIT_VHOST", "/")
	settings, err := LoadSettings()
	if err != nil {
		t.Fatal(err)
	}
	expect(t, "database url", settings.DatabaseURL, "postgres://swecc:p%40ss%2Fw%3Ard%3F@localhost:5432/swecc_test")
	expect(t, "amqp url", settings.AMQPURL, "amqp://guest:p%40ss%2Fw%3Ard%3F@localhost:5672/%2F")
}

func TestAPIKeyIsReadWithoutTheNewlineOfAPastedSecret(t *testing.T) {
	for value, want := range map[string]string{"": "", " \n": "", "abc\n": "abc"} {
		t.Setenv("KNOWLEDGE_API_KEY", value)
		settings, err := LoadSettings()
		if err != nil {
			t.Fatal(err)
		}
		expect(t, "key", settings.APIKey, want)
	}
}
