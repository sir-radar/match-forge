package app

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestExternalArchiveChunkParameters(t *testing.T) {
	cursor := encodeExternalCursor(ExternalPrediction{ID: "019a8a6e-0000-7000-8000-000000000001",
		PredictionDate: "2026-11-16", CollectedAt: time.Date(2026, 11, 16, 7, 1, 2, 3000, time.UTC)})
	asOf := "2026-11-16T08:00:00Z"
	for query, valid := range map[string]bool{
		"":                        true,
		"limit=200":               true,
		"limit=200&as_of=" + asOf: true,
		"limit=200&as_of=" + asOf + "&cursor=" + cursor: true,
		"limit=9":                                 false,
		"limit=501":                               false,
		"cursor=" + cursor:                        false,
		"limit=200&cursor=" + cursor:              false,
		"limit=200&as_of=2999-01-01T00:00:00Z":    false,
		"limit=200&as_of=" + asOf + "&cursor=bad": false,
	} {
		_, err := parseExternalChunk(httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?"+query, nil))
		if (err == nil) != valid {
			t.Errorf("%q: error %v, want valid %v", query, err, valid)
		}
	}
	decoded, err := decodeExternalCursor(cursor)
	if err != nil || decoded.PredictionDate != "2026-11-16" || decoded.CollectedAt.Nanosecond() != 3000 {
		t.Fatalf("cursor round trip = %+v, %v", decoded, err)
	}
}

func TestExternalArchiveRejectsInvalidChunkBeforeQuerying(t *testing.T) {
	response := httptest.NewRecorder()
	newAdminTestApp(&syncRunnerStub{}).Handler().ServeHTTP(response,
		httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?limit=5000", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status = %d %s", response.Code, response.Body)
	}
}
