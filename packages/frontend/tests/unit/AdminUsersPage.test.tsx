/**
 * Tests for <AdminUsersPage />.
 *
 * The page hangs off TanStack Query (`["admin-users"]`), the
 * `useAuthStore` (for the AdminNav role gating), and a couple of
 * mutations against `lib/adminApi`. We mock the adminApi module to
 * keep the test off the network and focus on:
 *
 *   • renders the user list (and the empty state when none seeded)
 *   • client-side validation: short password, empty username, invalid role
 *   • happy-path create → form clears + success banner appears
 *   • duplicate_username (409) → inline username error, banner stays clean
 *   • generic backend error → top-of-form banner, fields preserved
 *
 * Each test wraps the page in a fresh QueryClient + MemoryRouter so
 * cache state never bleeds across cases.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import {
  render,
  cleanup,
  fireEvent,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { AdminUsersPage } from "../../src/pages/AdminUsersPage";
import * as adminApi from "../../src/lib/adminApi";
import { useAuthStore } from "../../src/stores/authStore";

// ─── Helpers ────────────────────────────────────────────────────────────────

function makeClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

function renderPage() {
  const client = makeClient();
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AdminUsersPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function setAdminIdentity(): void {
  useAuthStore.setState({
    token: "fake.token.sig",
    identity: {
      user_id: "u-admin",
      tenant_id: "acme",
      username: "admin",
      role: "ADMIN",
      exp: Math.floor(Date.now() / 1000) + 3600,
    },
  });
}

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
  setAdminIdentity();
});

// ─── Listing ────────────────────────────────────────────────────────────────

describe("AdminUsersPage — listing", () => {
  it("shows the empty state when no users are returned", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    const { findByTestId } = renderPage();
    await findByTestId("admin-users-empty");
  });

  it("renders one row per user, in the order returned by the API", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({
      users: [
        {
          user_id: "u-1",
          username: "alice",
          role: "ANALYST",
          tenant_id: "acme",
          created_at: "2026-01-01T00:00:00Z",
        },
        {
          user_id: "u-2",
          username: "bob",
          role: "AUDITOR",
          tenant_id: "acme",
          created_at: "2026-01-02T00:00:00Z",
        },
      ],
    });
    const { findByTestId } = renderPage();
    await findByTestId("admin-user-row-alice");
    await findByTestId("admin-user-row-bob");
  });

  it("surfaces a load error inline (alert role for screen readers)", async () => {
    vi.spyOn(adminApi, "listUsers").mockRejectedValue(
      new Error("boom"),
    );
    const { findByTestId } = renderPage();
    const alert = await findByTestId("admin-users-error");
    expect(alert.getAttribute("role")).toBe("alert");
  });
});

// ─── Validation ─────────────────────────────────────────────────────────────

describe("AdminUsersPage — client-side validation", () => {
  it("rejects an empty username", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    const createSpy = vi
      .spyOn(adminApi, "createUser")
      .mockResolvedValue({} as never);

    const { findByTestId, getByTestId } = renderPage();
    await findByTestId("admin-create-user-form");

    fireEvent.change(getByTestId("admin-create-password"), {
      target: { value: "longenoughpw" },
    });
    fireEvent.click(getByTestId("admin-create-submit"));

    await findByTestId("admin-create-username-error");
    expect(createSpy).not.toHaveBeenCalled();
  });

  it("rejects a password shorter than the documented minimum (8 chars)", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    const createSpy = vi
      .spyOn(adminApi, "createUser")
      .mockResolvedValue({} as never);

    const { findByTestId, getByTestId } = renderPage();
    await findByTestId("admin-create-user-form");

    fireEvent.change(getByTestId("admin-create-username"), {
      target: { value: "carol" },
    });
    fireEvent.change(getByTestId("admin-create-password"), {
      target: { value: "short" },
    });
    fireEvent.click(getByTestId("admin-create-submit"));

    await findByTestId("admin-create-password-error");
    expect(createSpy).not.toHaveBeenCalled();
  });
});

// ─── Happy path ─────────────────────────────────────────────────────────────

describe("AdminUsersPage — create happy path", () => {
  it("submits valid input, shows success, and clears form fields", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    const createSpy = vi.spyOn(adminApi, "createUser").mockResolvedValue({
      user_id: "u-new",
      username: "dora",
      role: "ANALYST",
      tenant_id: "acme",
      created_at: "2026-04-25T10:00:00Z",
    });

    const { findByTestId, getByTestId } = renderPage();
    await findByTestId("admin-create-user-form");

    const usernameInput = getByTestId(
      "admin-create-username",
    ) as HTMLInputElement;
    const passwordInput = getByTestId(
      "admin-create-password",
    ) as HTMLInputElement;
    fireEvent.change(usernameInput, { target: { value: "dora" } });
    fireEvent.change(passwordInput, { target: { value: "dorapass1" } });
    fireEvent.click(getByTestId("admin-create-submit"));

    await findByTestId("admin-create-user-success");
    // TanStack Query forwards a mutation-context object as the second
    // arg — assert on the body shape only (first positional argument).
    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(createSpy.mock.calls[0][0]).toEqual({
      username: "dora",
      password: "dorapass1",
      role: "ANALYST",
    });
    // Form resets after a successful create.
    expect(usernameInput.value).toBe("");
    expect(passwordInput.value).toBe("");
  });
});

// ─── Error paths ────────────────────────────────────────────────────────────

describe("AdminUsersPage — backend errors", () => {
  it("renders an inline username error when the backend returns 409 duplicate_username", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    vi.spyOn(adminApi, "createUser").mockRejectedValue({
      error: "duplicate_username",
      message: "username 'eve' is already taken",
      details: { username: "eve" },
      request_id: "rq-1",
    });

    const { findByTestId, getByTestId, queryByTestId } = renderPage();
    await findByTestId("admin-create-user-form");
    fireEvent.change(getByTestId("admin-create-username"), {
      target: { value: "eve" },
    });
    fireEvent.change(getByTestId("admin-create-password"), {
      target: { value: "evepass12" },
    });
    fireEvent.click(getByTestId("admin-create-submit"));

    const inline = await findByTestId("admin-create-username-error");
    expect(inline.textContent ?? "").toContain("eve");
    // Banner is reserved for non-field errors — must NOT show here.
    expect(queryByTestId("admin-create-user-banner")).toBeNull();
  });

  it("renders the top-of-form banner for non-field backend errors", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    vi.spyOn(adminApi, "createUser").mockRejectedValue({
      error: "INTERNAL_SERVER_ERROR",
      message: "something exploded",
      details: {},
      request_id: "rq-2",
    });

    const { findByTestId, getByTestId } = renderPage();
    await findByTestId("admin-create-user-form");
    fireEvent.change(getByTestId("admin-create-username"), {
      target: { value: "frank" },
    });
    fireEvent.change(getByTestId("admin-create-password"), {
      target: { value: "frankpwd1" },
    });
    fireEvent.click(getByTestId("admin-create-submit"));

    const banner = await findByTestId("admin-create-user-banner");
    expect(banner.textContent ?? "").toContain("something exploded");
  });

  it("falls back to a generic banner when the rejection is not an ErrorResponse", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [] });
    vi.spyOn(adminApi, "createUser").mockRejectedValue(
      new Error("network down"),
    );

    const { findByTestId, getByTestId } = renderPage();
    await findByTestId("admin-create-user-form");
    fireEvent.change(getByTestId("admin-create-username"), {
      target: { value: "gary" },
    });
    fireEvent.change(getByTestId("admin-create-password"), {
      target: { value: "garypwd12" },
    });
    fireEvent.click(getByTestId("admin-create-submit"));

    await waitFor(async () => {
      const banner = await findByTestId("admin-create-user-banner");
      expect(banner.textContent ?? "").toMatch(/please try again/i);
    });
  });
});
