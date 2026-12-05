package app

import (
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"testing"
	"time"
)

func TestFixtureMatchdayDatabaseUsesCanonicalLocalDate(t *testing.T) {
	pool := servingDatabasePool(t)
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, NewPostgresProductStore(pool))
	tests := []struct {
		zone, day       string
		inside, outside []string
	}{
		{
			zone: "America/Santiago", day: "2026-09-06",
			inside:  []string{"2026-09-06T04:00:00Z", "2026-09-07T02:59:59Z"},
			outside: []string{"2026-09-06T03:59:59Z", "2026-09-07T03:00:00Z"},
		},
		{
			zone: "America/St_Johns", day: "2009-11-01",
			inside:  []string{"2009-11-01T02:30:00Z", "2009-11-01T03:30:00Z"},
			outside: []string{"2009-11-01T02:31:00Z", "2009-11-02T03:30:00Z"},
		},
		{
			zone: "Pacific/Apia", day: "2011-12-30",
			outside: []string{"2011-12-30T09:59:59Z", "2011-12-30T10:00:00Z"},
		},
		{
			zone: "America/New_York", day: "2040-12-31",
			inside:  []string{"2040-12-31T05:00:00Z", "2041-01-01T04:59:59Z"},
			outside: []string{"2040-12-31T04:59:59Z", "2041-01-01T05:00:00Z"},
		},
	}
	for _, tc := range tests {
		t.Run(tc.zone, func(t *testing.T) {
			var all, want []string
			for index, raw := range append(slices.Clone(tc.inside), tc.outside...) {
				kickoff, err := time.Parse(time.RFC3339, raw)
				if err != nil {
					t.Fatal(err)
				}
				fixture := eventFixture(t, pool, tc.zone+" "+raw, kickoff)
				mustExec(t, pool, `UPDATE football.product_competitions SET season_label=$2
					WHERE competition_id=(SELECT competition_id FROM football.product_fixtures WHERE fixture_id=$1)`, fixture, tc.day[:4])
				all = append(all, fixture)
				if index < len(tc.inside) {
					want = append(want, fixture)
				}
			}
			query := url.Values{"date": {tc.day}, "timezone": {tc.zone}}
			response := httptest.NewRecorder()
			application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/fixtures?"+query.Encode(), nil))
			var body struct{ Groups []FixtureGroup }
			if err := json.Unmarshal(response.Body.Bytes(), &body); err != nil || response.Code != http.StatusOK {
				t.Fatalf("fixtures status %d body %s", response.Code, response.Body)
			}
			var got []string
			for _, group := range body.Groups {
				for _, fixture := range group.Fixtures {
					got = append(got, fixture.ID)
				}
			}
			slices.Sort(got)
			slices.Sort(want)
			if !slices.Equal(got, want) {
				t.Fatalf("got %v, want %v; seeded %v", got, want, all)
			}
		})
	}
}
