/**
 * AdminUsersPage — Phase B admin user management.
 *
 * Two-pane layout:
 *   - Left: live list of every user in the caller's tenant. Sorted by
 *     created_at ASC then username ASC (matches the backend listing
 *     order so the table layout stays stable across reloads).
 *   - Right: minimal create-user form with inline validation and a
 *     special-case 409 ("username taken") field-level error.
 *
 * Data flow:
 *   - TanStack Query owns the user list under the `["admin-users"]`
 *     key. The create mutation invalidates that key on success so the
 *     left pane refreshes without a reload.
 *   - Local component state owns form fields. We don't persist them
 *     to a store — a half-typed user record isn't worth surviving a
 *     navigation.
 *
 * Validation rules (mirror the backend body model):
 *   - username: non-empty
 *   - password: ≥ 8 chars
 *   - role: one of {ADMIN, ANALYST, AUDITOR}
 *
 * The page expects to render under <AdminOnlyRoute> in App.tsx; it
 * doesn't re-check the role itself.
 */
import { useState } from "react";
import type { FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ErrorResponse } from "shared/types";
import {
  createUser,
  listUsers,
  type CreateUserRequest,
  type UserSummary,
  type UsersListResponse,
} from "../lib/adminApi";
import type { Role } from "../lib/auth";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";
import { AdminNav } from "../components/common/AdminNav";

const ALL_ROLES: Role[] = ["ADMIN", "ANALYST", "AUDITOR"];
const PASSWORD_MIN = 8;

function isErrorResponse(v: unknown): v is ErrorResponse {
  return (
    typeof v === "object" &&
    v !== null &&
    "error" in v &&
    "message" in v &&
    typeof (v as Record<string, unknown>).message === "string"
  );
}

// ─── User table ─────────────────────────────────────────────────────────────

function AdminUserTable({
  users,
  isLoading,
  error,
}: {
  users: UserSummary[];
  isLoading: boolean;
  error: Error | null;
}) {
  if (isLoading) {
    return (
      <div className="text-sm text-gray-400" data-testid="admin-users-loading">
        Loading users…
      </div>
    );
  }
  if (error) {
    return (
      <div
        role="alert"
        data-testid="admin-users-error"
        className="rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700"
      >
        Failed to load users: {error.message}
      </div>
    );
  }
  if (users.length === 0) {
    return (
      <div className="text-sm text-gray-500" data-testid="admin-users-empty">
        No users yet — create the first one with the form on the right.
      </div>
    );
  }
  return (
    <div
      className="overflow-hidden rounded-md border border-gray-200 bg-white"
      data-testid="admin-users-table"
    >
      <table className="min-w-full divide-y divide-gray-200 text-sm">
        <thead className="bg-gray-50">
          <tr>
            <th className="px-3 py-2 text-left font-medium text-gray-700">
              Username
            </th>
            <th className="px-3 py-2 text-left font-medium text-gray-700">
              Role
            </th>
            <th className="px-3 py-2 text-left font-medium text-gray-700">
              Created
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {users.map((u) => (
            <tr key={u.user_id} data-testid={`admin-user-row-${u.username}`}>
              <td className="px-3 py-1.5 font-mono text-gray-800">
                {u.username}
              </td>
              <td className="px-3 py-1.5">
                <span className="rounded bg-gray-100 px-1.5 py-0.5 text-xs text-gray-700">
                  {u.role}
                </span>
              </td>
              <td className="px-3 py-1.5 font-mono text-xs text-gray-500">
                {new Date(u.created_at).toISOString().slice(0, 19).replace("T", " ")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ─── Create form ────────────────────────────────────────────────────────────

interface FormErrors {
  username?: string;
  password?: string;
  role?: string;
  /** Top-of-form banner for non-field errors (network, 5xx, etc.) */
  banner?: string;
}

function CreateUserForm({
  onCreated,
}: {
  onCreated: (u: UserSummary) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("ANALYST");
  const [errors, setErrors] = useState<FormErrors>({});

  const mutation = useMutation<UserSummary, ErrorResponse, CreateUserRequest>({
    mutationFn: createUser,
    onSuccess: (u) => {
      // Reset to defaults so the admin can chain creates.
      setUsername("");
      setPassword("");
      setRole("ANALYST");
      setErrors({});
      onCreated(u);
    },
    onError: (err) => {
      if (isErrorResponse(err)) {
        if (err.error === "duplicate_username") {
          setErrors({ username: err.message });
        } else {
          setErrors({ banner: err.message });
        }
      } else {
        setErrors({ banner: "Failed to create user — please try again." });
      }
    },
  });

  function validate(): FormErrors {
    const next: FormErrors = {};
    if (!username.trim()) next.username = "Username is required.";
    if (password.length < PASSWORD_MIN) {
      next.password = `Password must be at least ${PASSWORD_MIN} characters.`;
    }
    if (!ALL_ROLES.includes(role)) next.role = "Pick a valid role.";
    return next;
  }

  function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const next = validate();
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    mutation.mutate({
      username: username.trim(),
      password,
      role,
    });
  }

  const submitting = mutation.isPending;

  return (
    <form
      onSubmit={onSubmit}
      className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm space-y-3"
      data-testid="admin-create-user-form"
      noValidate
    >
      <h2 className="text-sm font-semibold text-gray-900">Create a user</h2>

      {errors.banner && (
        <div
          role="alert"
          data-testid="admin-create-user-banner"
          className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
        >
          {errors.banner}
        </div>
      )}

      <div>
        <label
          htmlFor="admin-create-username"
          className="block text-xs font-medium text-gray-700 mb-1"
        >
          Username
        </label>
        <input
          id="admin-create-username"
          data-testid="admin-create-username"
          type="text"
          autoComplete="off"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          disabled={submitting}
          className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
        />
        {errors.username && (
          <p
            className="mt-1 text-xs text-rose-700"
            data-testid="admin-create-username-error"
          >
            {errors.username}
          </p>
        )}
      </div>

      <div>
        <label
          htmlFor="admin-create-password"
          className="block text-xs font-medium text-gray-700 mb-1"
        >
          Password
        </label>
        <input
          id="admin-create-password"
          data-testid="admin-create-password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          disabled={submitting}
          className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
        />
        {errors.password && (
          <p
            className="mt-1 text-xs text-rose-700"
            data-testid="admin-create-password-error"
          >
            {errors.password}
          </p>
        )}
      </div>

      <div>
        <label
          htmlFor="admin-create-role"
          className="block text-xs font-medium text-gray-700 mb-1"
        >
          Role
        </label>
        <select
          id="admin-create-role"
          data-testid="admin-create-role"
          value={role}
          onChange={(e) => setRole(e.target.value as Role)}
          disabled={submitting}
          className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 bg-white"
        >
          {ALL_ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        {errors.role && (
          <p
            className="mt-1 text-xs text-rose-700"
            data-testid="admin-create-role-error"
          >
            {errors.role}
          </p>
        )}
      </div>

      <button
        type="submit"
        data-testid="admin-create-submit"
        disabled={submitting}
        className="w-full inline-flex justify-center items-center rounded-md bg-indigo-600 px-3 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-700 disabled:bg-indigo-300 disabled:cursor-not-allowed transition-colors"
      >
        {submitting ? "Creating…" : "Create user"}
      </button>
    </form>
  );
}

// ─── Page layout ────────────────────────────────────────────────────────────

function AdminLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-200 px-6 py-3 flex items-center gap-3">
        <span className="font-semibold text-gray-900 text-sm tracking-tight">
          PrivacyLens · Admin
        </span>
        <AdminNav />
        <div className="flex-1" />
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-screen-lg mx-auto px-6 py-6">{children}</main>
    </div>
  );
}

export function AdminUsersPage() {
  const queryClient = useQueryClient();
  const { data, isLoading, error } = useQuery<UsersListResponse, Error>({
    queryKey: ["admin-users"],
    queryFn: listUsers,
    staleTime: 30_000,
  });
  const users = data?.users ?? [];
  const [lastCreated, setLastCreated] = useState<UserSummary | null>(null);

  function handleCreated(u: UserSummary) {
    setLastCreated(u);
    queryClient.invalidateQueries({ queryKey: ["admin-users"] });
  }

  return (
    <AdminLayout>
      <div className="grid grid-cols-1 lg:grid-cols-[1fr_360px] gap-6 items-start">
        <section>
          <div className="flex items-baseline justify-between mb-3">
            <h1 className="text-base font-semibold text-gray-900">Users</h1>
            <span className="text-xs text-gray-500">
              {users.length} total
            </span>
          </div>
          <AdminUserTable
            users={users}
            isLoading={isLoading}
            error={error ?? null}
          />
        </section>
        <aside className="space-y-3">
          {lastCreated && (
            <div
              role="status"
              data-testid="admin-create-user-success"
              className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
            >
              Created <span className="font-mono">{lastCreated.username}</span>{" "}
              ({lastCreated.role}).
            </div>
          )}
          <CreateUserForm onCreated={handleCreated} />
        </aside>
      </div>
    </AdminLayout>
  );
}
