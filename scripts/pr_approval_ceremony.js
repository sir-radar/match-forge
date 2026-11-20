"use strict";

const path = "/admin/approvals";
const byId = (id) => document.getElementById(id);
const feedback = byId("feedback");
const supported = window.isSecureContext && window.PublicKeyCredential
  && typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function"
  && typeof PublicKeyCredential.parseCreationOptionsFromJSON === "function"
  && typeof PublicKeyCredential.prototype.toJSON === "function";

async function post(action, body = {}) {
  const response = await fetch(path + "/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    cache: "no-store",
    credentials: "same-origin",
    signal: AbortSignal.timeout(30_000),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? "Approval service unavailable.");
  return result;
}

function report(error) {
  feedback.textContent = error.name === "NotAllowedError" || error.name === "AbortError"
    ? "Passkey prompt canceled or timed out. No decision was recorded."
    : error.message;
}

function decisions(panel) {
  const input = { number: Number(panel.dataset.pr), binding: panel.dataset.binding };
  const buttons = [byId("approve"), byId("reject")];
  const retry = byId("retry");
  const prepared = new Map();
  let busy = false;
  let expiryTimer;

  function enable(value) {
    buttons.forEach((button) => { button.disabled = !value; });
  }

  async function prepare() {
    if (busy) return;
    busy = true;
    clearTimeout(expiryTimer);
    enable(false);
    retry.hidden = true;
    feedback.textContent = "Checking the exact review against live main…";
    try {
      await Promise.all(buttons.map(async ({ id }) => {
        const challenge = await post("prepare", { ...input, decision: id });
        prepared.set(id, challenge);
      }));
      feedback.textContent = "Review the bound change below before choosing Approve or Reject.";
      enable(true);
      const expiry = Math.min(...[...prepared.values()].map((item) => item.expires));
      expiryTimer = setTimeout(() => {
        enable(false);
        retry.hidden = false;
        if (!busy) feedback.textContent = "Decision challenge expired.";
      }, Math.max(0, expiry * 1000 - Date.now()));
    } catch (error) {
      report(error);
      retry.hidden = false;
    } finally {
      busy = false;
    }
  }

  async function decide(event) {
    if (busy) return;
    const challenge = prepared.get(event.currentTarget.id);
    if (!challenge || Date.now() >= challenge.expires * 1000) {
      enable(false);
      retry.hidden = false;
      feedback.textContent = "Decision challenge expired.";
      return;
    }
    busy = true;
    enable(false);
    feedback.textContent = "Waiting for your passkey…";
    try {
      const credential = await navigator.credentials.get({
        publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(challenge.publicKey),
      });
      if (!credential) throw new DOMException("Canceled", "NotAllowedError");
      const result = await post("decide", {
        ...input, nonce: challenge.nonce, response: credential.toJSON(),
      });
      feedback.textContent = result.shadow
        ? "The signed decision was recorded in shadow mode."
        : result.decision === "approve"
          ? "Approval recorded. The controller will verify the remaining gates."
          : "Rejection recorded. This exact review is blocked.";
      retry.hidden = true;
    } catch (error) {
      report(error);
      retry.hidden = false;
    } finally {
      busy = false;
    }
  }

  retry.addEventListener("click", prepare);
  buttons.forEach((button) => button.addEventListener("click", decide));
  void prepare();
}

function credentialManagement() {
  const register = byId("register");
  const revoke = byId("revoke");
  const authorize = byId("authorize");
  const section = byId("owner-authorization");
  let request;

  function candidate(message, pending) {
    byId("credential-message").value = message;
    byId("owner-signature").value = "";
    request = pending;
    section.hidden = false;
    byId("owner-signature").focus();
  }

  register?.addEventListener("click", async () => {
    register.disabled = true;
    try {
      const options = await post("register");
      const credential = await navigator.credentials.create({
        publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options.publicKey),
      });
      if (!credential) throw new DOMException("Canceled", "NotAllowedError");
      const { message } = await post("registration", { nonce: options.nonce, response: credential.toJSON() });
      candidate(message, { action: "enroll", nonce: options.nonce });
    } catch (error) {
      report(error);
    } finally {
      register.disabled = false;
    }
  });

  revoke?.addEventListener("click", async () => {
    const id = byId("passkey-id").value;
    try {
      const { message } = await post("revocation-message", { id });
      candidate(message, { action: "revoke", id });
    } catch (error) {
      report(error);
    }
  });

  authorize?.addEventListener("click", async () => {
    if (!request) return;
    authorize.disabled = true;
    try {
      await post(request.action, { ...request, signature: byId("owner-signature").value });
      window.location.reload();
    } catch (error) {
      report(error);
      authorize.disabled = false;
    }
  });
}

if (feedback) {
  if (supported) {
    credentialManagement();
    const decision = byId("decision");
    if (decision) decisions(decision);
  } else {
    if (byId("register")) byId("register").disabled = true;
    feedback.textContent = "Use an up-to-date browser with a configured passkey or user-verifying security key.";
  }
}
