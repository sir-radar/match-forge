"use strict";

// Local owner passkey enrollment (Issue #430). The terminal that ran
// `make owner-auth-enroll` passes the session and its one-time pairing secret
// in the URL fragment, which browsers never send to a server.
const path = "/admin/approvals/enroll";
const byId = (id) => document.getElementById(id);
const feedback = byId("feedback");
const supported = window.isSecureContext && window.PublicKeyCredential
  && typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function"
  && typeof PublicKeyCredential.parseCreationOptionsFromJSON === "function"
  && typeof PublicKeyCredential.prototype.toJSON === "function";
const fragment = new URLSearchParams(window.location.hash.slice(1));
const pairing = { session: fragment.get("s") ?? "", secret: fragment.get("k") ?? "" };
const sections = ["create", "compare", "verify", "done"];
let busy = false;
let current = "";
// Check code of the passkey created in this browser for this session. It is
// kept per session so a resumed `make owner-auth-enroll` page still knows it.
const remembered = "matchforge-enroll-check:" + pairing.session;
let created = "";
try { created = localStorage.getItem(remembered) ?? ""; } catch { created = ""; }

async function checkCode(rawId) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", rawId));
  const hex = [...digest.slice(0, 4)].map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
  return hex.slice(0, 4) + "-" + hex.slice(4);
}

async function post(action, body = {}) {
  const response = await fetch(path + "/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...pairing, ...body }),
    cache: "no-store",
    credentials: "omit",
    signal: AbortSignal.timeout(30_000),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error ?? "The local enrollment service is unavailable.");
  return result;
}

function show(name) {
  sections.forEach((id) => { byId(id).hidden = id !== name; });
}

function report(error) {
  feedback.textContent = error.name === "NotAllowedError" || error.name === "AbortError"
    ? "Touch ID was canceled or timed out. Nothing changed; try again."
    : error.message;
}

async function refresh() {
  if (busy) return;
  let state;
  try {
    state = await post("state");
  } catch (error) {
    report(error);
    return;
  }
  // The code comes from this page's own credential, never from the server, so
  // a passkey registered by anything else cannot show a matching code.
  byId("check-code").textContent = created || "unavailable";
  // Only a state change replaces the message, so errors stay readable.
  if (state.state === current) return;
  current = state.state;
  if (state.state === "waiting") {
    show("create");
    feedback.textContent = "Ready to create the owner passkey.";
  } else if (state.state === "candidate") {
    show("compare");
    feedback.textContent = created && created === state.check
      ? "Waiting for your SSH signature in the terminal…"
      : "A passkey this page did not create is pending. Do not sign; press Control-C in the terminal.";
  } else if (state.state === "enrolled") {
    show("verify");
    feedback.textContent = "Signed and stored. One Touch ID check remains.";
  } else {
    try { localStorage.removeItem(remembered); } catch { /* nothing stored */ }
    show("done");
    feedback.textContent = "Enrollment verified with Touch ID.";
    clearInterval(timer);
  }
}

async function create() {
  if (busy) return;
  busy = true;
  byId("create-passkey").disabled = true;
  feedback.textContent = "Waiting for Touch ID…";
  try {
    const options = await post("options");
    const credential = await navigator.credentials.create({
      publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options.publicKey),
    });
    if (!credential) throw new DOMException("Canceled", "NotAllowedError");
    const code = await checkCode(credential.rawId);
    await post("register", { response: credential.toJSON() });
    created = code;
    try { localStorage.setItem(remembered, code); } catch { /* the code stays in memory */ }
  } catch (error) {
    report(error);
  } finally {
    busy = false;
    byId("create-passkey").disabled = false;
  }
  await refresh();
}

async function verify() {
  if (busy) return;
  busy = true;
  byId("verify-passkey").disabled = true;
  feedback.textContent = "Waiting for Touch ID…";
  try {
    const options = await post("verify-options");
    const credential = await navigator.credentials.get({
      publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options.publicKey),
    });
    if (!credential) throw new DOMException("Canceled", "NotAllowedError");
    await post("verify", { response: credential.toJSON() });
  } catch (error) {
    report(error);
  } finally {
    busy = false;
    byId("verify-passkey").disabled = false;
  }
  await refresh();
}

let timer;
if (!supported) {
  feedback.textContent = "Use Safari 18.4 or later or a current Chrome with Touch ID available.";
} else if (!/^[0-9a-f]{64}$/.test(pairing.session) || !/^[0-9a-f]{64}$/.test(pairing.secret)) {
  feedback.textContent = "Open this page from `make owner-auth-enroll` in your terminal.";
} else {
  // Keep the pairing secret out of history and any later navigation.
  history.replaceState(null, "", path);
  byId("create-passkey").addEventListener("click", create);
  byId("verify-passkey").addEventListener("click", verify);
  timer = setInterval(refresh, 2000);
  void refresh();
}
