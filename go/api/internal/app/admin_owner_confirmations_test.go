package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

const manifestConfirmation = `{"subject_kind":"DELETION_MANIFEST",
	"subject":{"manifest_sha256":"` + "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" + `"},
	"shown":{"tables":{"football.product_team_match_history":3},"backup_id":"b-1","rehearsal":"r-1"}}`

func ownerConfirmationRequest(t *testing.T, mutate func(*http.Request)) *httptest.ResponseRecorder {
	t.Helper()
	session, err := issueOwnerSession("owner-secret", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	request := localAdminTestRequest(http.MethodPost, "/v1/admin/owner-confirmations", strings.NewReader(manifestConfirmation))
	request.Header.Set(ownerSessionHeader, session.Token)
	mutate(request)
	response := httptest.NewRecorder()
	ownerTestApp().Handler().ServeHTTP(response, request)
	return response
}

func TestOwnerConfirmationNeedsAnOwnerSessionFromTheAdmin(t *testing.T) {
	expired, err := issueOwnerSession("owner-secret", time.Now().Add(-ownerSessionLifetime-time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*http.Request){
		"bearer credential": func(r *http.Request) { r.Header.Set("Authorization", "Bearer owner-secret") },
		"bearer only": func(r *http.Request) {
			r.Header.Del(ownerSessionHeader)
			r.Header.Del("Origin")
			r.Header.Set("Authorization", "Bearer owner-secret")
		},
		"no session":      func(r *http.Request) { r.Header.Del(ownerSessionHeader) },
		"expired session": func(r *http.Request) { r.Header.Set(ownerSessionHeader, expired.Token) },
		"forged session":  func(r *http.Request) { r.Header.Set(ownerSessionHeader, "1.2.3") },
	} {
		if response := ownerConfirmationRequest(t, mutate); response.Code != http.StatusForbidden {
			t.Errorf("%s: %d %s", name, response.Code, response.Body.String())
		}
	}
	// A valid session reaches the store; the unit app has no database.
	if response := ownerConfirmationRequest(t, func(*http.Request) {}); response.Code != http.StatusServiceUnavailable {
		t.Fatalf("valid session: %d %s", response.Code, response.Body.String())
	}
	bad := ownerConfirmationRequest(t, func(r *http.Request) {
		r.Body = io.NopCloser(strings.NewReader(`{"subject_kind":"OTHER","subject":{},"shown":{}}`))
	})
	if bad.Code != http.StatusBadRequest {
		t.Fatalf("unknown subject kind: %d", bad.Code)
	}
}

func TestOwnerSessionIsIssuedOnlyToTheAdmin(t *testing.T) {
	for origin, want := range map[string]int{"": http.StatusForbidden, "http://127.0.0.1:3000": http.StatusCreated} {
		request := localAdminTestRequest(http.MethodPost, "/v1/admin/owner-session", strings.NewReader(`{}`))
		request.Header.Set("Authorization", "Bearer owner-secret")
		if origin == "" {
			request.Header.Del("Origin")
		}
		response := httptest.NewRecorder()
		ownerTestApp().Handler().ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("origin %q: %d %s", origin, response.Code, response.Body.String())
		}
	}
}

func TestDatabaseOwnerConfirmationsBindTheExactChange(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	store := NewPostgresProductStore(pool)
	expires := time.Now().Add(10 * time.Minute)
	manifest := ownerConfirmationInput{SubjectKind: "DELETION_MANIFEST",
		Subject: json.RawMessage(`{"manifest_sha256":"` + strings.Repeat("b", 64) + `"}`),
		Shown:   json.RawMessage(`{"tables":{},"backup_id":"b","rehearsal":"r"}`)}
	confirmed, err := store.recordOwnerConfirmation(ctx, manifest, expires)
	if err != nil || confirmed.SubjectSHA256 != strings.Repeat("b", 64) || confirmed.ControlSeq != nil {
		t.Fatalf("manifest confirmation: %+v %v", confirmed, err)
	}
	if _, err = store.recordOwnerConfirmation(ctx, manifest, time.Now().Add(-time.Second)); sqlState(err) != "MFP03" {
		t.Fatalf("expired session accepted: %v", err)
	}
	if _, err = store.recordOwnerConfirmation(ctx, manifest, time.Now().Add(time.Hour)); sqlState(err) != "MFP03" {
		t.Fatalf("over-long session accepted: %v", err)
	}
	missing := manifest
	missing.Shown = json.RawMessage(`{"tables":{}}`)
	if _, err = store.recordOwnerConfirmation(ctx, missing, expires); sqlState(err) != "22023" {
		t.Fatalf("manifest without backup and rehearsal accepted: %v", err)
	}
}

func TestDatabaseReinstatementConfirmationsBindDigestAndControlSeq(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	store := NewPostgresProductStore(pool)
	expires := time.Now().Add(10 * time.Minute)
	code := fmt.Sprintf("go_confirm_%d", time.Now().UnixNano())
	mustExec(t, pool, `INSERT INTO football.providers (id, code, name, source_type) VALUES (gen_random_uuid(), $1, $1, 'manual')`, code)
	seq := queryInt(t, pool, `SELECT control_seq FROM football.providers WHERE code=$1`, code)
	decision := fmt.Sprintf(`{"provider_code":%q,"kind":"TRUST","state":"RESTRICTED","canonical_level":"CONFIRMED_ONLY",
		"model_input_level":"NONE","cause":"INTEGRITY","origin":"MANUAL","actor":"owner","reason":"r","evidence":{},
		"expected_control_seq":%d}`, code, seq)
	reinstatement := ownerConfirmationInput{SubjectKind: "REINSTATEMENT", Subject: json.RawMessage(decision),
		Shown: json.RawMessage(`{"checklist":[]}`)}
	confirmed, err := store.recordOwnerConfirmation(ctx, reinstatement, expires)
	if err != nil || confirmed.ControlSeq == nil || int(*confirmed.ControlSeq) != seq {
		t.Fatalf("reinstatement confirmation: %+v %v", confirmed, err)
	}
	assertDigestAndShown(t, pool, decision, code, confirmed)
	stale := reinstatement
	stale.Subject = json.RawMessage(strings.Replace(decision, fmt.Sprintf(`"expected_control_seq":%d`, seq),
		fmt.Sprintf(`"expected_control_seq":%d`, seq+1000), 1))
	if _, err = store.recordOwnerConfirmation(ctx, stale, expires); sqlState(err) != "MFP09" {
		t.Fatalf("stale control_seq accepted: %v", err)
	}
	if _, err = pool.Exec(ctx, `UPDATE football.owner_confirmations SET shown='{}' WHERE confirmation_id=$1`,
		confirmed.ConfirmationID); err == nil {
		t.Fatal("owner confirmations are append-only")
	}
}

func assertDigestAndShown(t *testing.T, pool *pgxpool.Pool, decision, code string, confirmed ownerConfirmation) {
	t.Helper()
	reformatted := strings.Join(strings.Fields(decision), " ")
	if digest := queryString(t, pool, `SELECT football.provider_decision_digest($1::jsonb)`, reformatted); digest != confirmed.SubjectSHA256 {
		t.Fatalf("digest depends on formatting: %s vs %s", digest, confirmed.SubjectSHA256)
	}
	if shown := queryString(t, pool, `SELECT (shown->'decision'->>'provider_code') FROM football.owner_confirmations
		WHERE confirmation_id=$1`, confirmed.ConfirmationID); shown != code {
		t.Fatalf("shown decision %s", shown)
	}
}

func sqlState(err error) string {
	var pgError *pgconn.PgError
	if errors.As(err, &pgError) {
		return pgError.Code
	}
	return ""
}
