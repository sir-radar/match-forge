import { createHash, generateKeyPairSync, verify } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const origin = "https://localhost:8443";
const path = "/admin/approvals";
const credentialId = Buffer.from("matchforge-browser-test");
const challenge = Buffer.alloc(32, 7);
const sha = "e".repeat(64);

test("Admin renders the approval queue and locked state on the server", async ({ request, page }) => {
  const response = await request.get(path);
  expect(response.ok()).toBe(true);
  const html = await response.text();
  expect(html).toContain("<h1>Approvals</h1>");
  expect(html).toContain("Unlock the owner session to view approval records.");
  expect(html).toContain("Manage owner passkeys");
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Approvals", exact: true })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("an explicit click invokes a user-verifying passkey for the displayed decision", async ({
  page, context, browserName,
}) => {
  test.skip(browserName !== "chromium", "Virtual authenticator setup uses Chromium CDP");
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  const { authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2", transport: "internal", hasResidentKey: true,
      hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true,
    },
  });
  const keys = generateKeyPairSync("ec", { namedCurve: "prime256v1" });
  await cdp.send("WebAuthn.addCredential", {
    authenticatorId,
    credential: {
      credentialId: credentialId.toString("base64"),
      isResidentCredential: true, rpId: "localhost",
      privateKey: keys.privateKey.export({ type: "pkcs8", format: "der" }).toString("base64"),
      userHandle: Buffer.alloc(32, 1).toString("base64"), signCount: 0,
    },
  });
  let sent = 0;
  const script = readFileSync(resolve(__dirname, "../../scripts/pr_approval_ceremony.js"), "utf8");
  await page.route(origin + path + "**", async (route) => {
    const endpoint = new URL(route.request().url()).pathname;
    if (endpoint === path) {
      return route.fulfill({ contentType: "text/html", body:
        '<main><p id="feedback" role="status"></p>' +
        '<section id="decision" data-pr="383" data-binding="' + sha + '">' +
        '<button id="approve" disabled>Approve with passkey</button>' +
        '<button id="reject" disabled>Reject with passkey</button>' +
        '<button id="retry" hidden>Refresh decision challenge</button></section></main>' +
        '<script defer src="' + path + '/ceremony.js"></script>' });
    }
    if (endpoint === path + "/ceremony.js") {
      return route.fulfill({ contentType: "text/javascript", body: script });
    }
    const body = route.request().postDataJSON();
    expect(body.number).toBe(383);
    expect(body.binding).toBe(sha);
    if (endpoint === path + "/prepare") {
      return route.fulfill({ json: {
        nonce: body.decision, expires: Math.floor(Date.now() / 1000) + 120,
        publicKey: {
          challenge: challenge.toString("base64url"), rpId: "localhost", userVerification: "required",
          allowCredentials: [{ id: credentialId.toString("base64url"), type: "public-key" }],
        },
      } });
    }
    expect(endpoint).toBe(path + "/decide");
    expect(body.nonce).toBe("approve");
    const client = Buffer.from(body.response.response.clientDataJSON, "base64url");
    expect(JSON.parse(client.toString())).toMatchObject({
      type: "webauthn.get", origin, challenge: challenge.toString("base64url"),
    });
    const data = Buffer.from(body.response.response.authenticatorData, "base64url");
    expect(data[32] & 5).toBe(5);
    const signature = Buffer.from(body.response.response.signature, "base64url");
    expect(verify("sha256", Buffer.concat([data, createHash("sha256").update(client).digest()]),
      keys.publicKey, signature)).toBe(true);
    sent++;
    return route.fulfill({ json: { decision: "approve", shadow: false } });
  });

  await page.goto(origin + path);
  const approve = page.getByRole("button", { name: "Approve with passkey" });
  await expect(approve).toBeEnabled();
  expect(sent).toBe(0);
  await approve.press("Enter");
  await expect(page.getByRole("status")).toHaveText(
    "Approval recorded. The controller will verify the remaining gates.",
  );
  expect(sent).toBe(1);
});
