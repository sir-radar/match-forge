package app

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"net/http"
	"strconv"
	"strings"
	"time"
)

// An owner session lets the owner approve routine external-source actions
// without re-entering the credential for each one. The token is a signed,
// short-lived claim derived from the owner credential: rotating the credential
// revokes every session, and the API verifies the token on each action.
const (
	ownerSessionLifetime = 15 * time.Minute
	ownerSessionScope    = "external-sources"
	ownerSessionHeader   = "X-MatchForge-Owner-Session"
)

type ownerSession struct {
	Token     string    `json:"token"`
	ExpiresAt time.Time `json:"expires_at"`
}

func (application *App) startOwnerSession(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if application.config.AdminCLIToken == "" {
		application.resolutionError(response, http.StatusServiceUnavailable, "owner_credential_unconfigured",
			"The owner credential is not configured on the API", false, "")
		return
	}
	// Sessions are issued only to the Admin, so automation holding the bearer
	// credential cannot mint one for an owner confirmation without the Admin origin.
	origin := request.Header.Get("Origin")
	if origin == "" || origin != application.config.AllowedOrigin {
		application.resolutionError(response, http.StatusForbidden, "admin_origin_required",
			"Owner sessions are issued only to the Admin", false, "")
		return
	}
	if !validAdminToken(application.config.AdminCLIToken, request.Header.Get("Authorization")) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required",
			"The owner credential was not accepted", false, "")
		return
	}
	session, err := issueOwnerSession(application.config.AdminCLIToken, time.Now())
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.logger.Info("owner session issued", "expires_at", session.ExpiresAt, "remote", request.RemoteAddr)
	application.writeJSON(response, http.StatusCreated, session)
}

// checkOwnerSession validates only an existing owner session. Delivery uses it
// before accepting a ceremony request and independently verifies WebAuthn.
func (application *App) checkOwnerSession(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	// An unconfigured credential is an outage, not a rejected session, so
	// callers can say so instead of asking the owner to unlock again.
	if application.config.AdminCLIToken == "" {
		response.WriteHeader(http.StatusServiceUnavailable)
		return
	}
	if !validOwnerSession(application.config.AdminCLIToken, request.Header.Get(ownerSessionHeader), time.Now()) {
		response.WriteHeader(http.StatusForbidden)
		return
	}
	response.WriteHeader(http.StatusNoContent)
}

func issueOwnerSession(secret string, now time.Time) (ownerSession, error) {
	nonce := make([]byte, 12)
	if _, err := rand.Read(nonce); err != nil {
		return ownerSession{}, err
	}
	expires := now.Add(ownerSessionLifetime).Truncate(time.Second)
	claim := strconv.FormatInt(expires.Unix(), 10) + "." + base64.RawURLEncoding.EncodeToString(nonce)
	return ownerSession{Token: claim + "." + ownerSessionSignature(secret, claim), ExpiresAt: expires.UTC()}, nil
}

func ownerSessionSignature(secret, claim string) string {
	key := sha256.Sum256([]byte("matchforge-owner-session:" + secret))
	mac := hmac.New(sha256.New, key[:])
	mac.Write([]byte(ownerSessionScope + ":" + claim))
	return hex.EncodeToString(mac.Sum(nil))
}

func validOwnerSession(secret, token string, now time.Time) bool {
	if secret == "" || len(token) > 256 {
		return false
	}
	cut := strings.LastIndexByte(token, '.')
	if cut < 0 {
		return false
	}
	claim, signature := token[:cut], token[cut+1:]
	if !hmac.Equal([]byte(signature), []byte(ownerSessionSignature(secret, claim))) {
		return false
	}
	expiry, _, found := strings.Cut(claim, ".")
	seconds, err := strconv.ParseInt(expiry, 10, 64)
	if !found || err != nil {
		return false
	}
	expires := time.Unix(seconds, 0)
	return now.Before(expires) && expires.Sub(now) <= ownerSessionLifetime
}

// ownerApproved accepts either the owner credential or a current owner
// session for external-source actions.
func (application *App) ownerApproved(request *http.Request) bool {
	secret := application.config.AdminCLIToken
	return validAdminToken(secret, request.Header.Get("Authorization")) ||
		validOwnerSession(secret, request.Header.Get(ownerSessionHeader), time.Now())
}
