/**
 * Tests for <AdminDatasetWizardPage />.
 *
 * The wizard is a 4-step state machine. Rather than driving every
 * interaction in one giant test, we cover each transition in
 * isolation with an explicit state-machine assertion:
 *
 *   • upload step renders, button is disabled until a file is picked
 *   • upload success → infer step renders + auto-fires inferDatasetSchema
 *   • infer success → configure step renders with dataset-id pre-filled
 *   • register success → registered step shows the receipt
 *   • register bounds_violation → inline error stays on configure step
 *
 * adminApi is mocked so the test never touches the network. We do
 * NOT mock TanStack Query — its real behavior (mutation + state
 * transitions) is part of the contract under test.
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

import { AdminDatasetWizardPage } from "../../src/pages/AdminDatasetWizardPage";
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

function renderWizard() {
  return render(
    <QueryClientProvider client={makeClient()}>
      <MemoryRouter>
        <AdminDatasetWizardPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const UPLOAD_RESPONSE: adminApi.UploadResponse = {
  upload_id: "abc",
  filename: "employees.csv",
  size_bytes: 100,
  extension: ".csv",
};

const INFER_RESPONSE: adminApi.InferResponse = {
  upload_id: "abc",
  row_count: 5,
  columns: [
    {
      name: "salary",
      inferred_type: "numeric",
      duckdb_type: "DOUBLE",
      observed_min: 55000,
      observed_max: 110000,
      null_count: 0,
      distinct_count: 5,
      distinct_values: null,
      suggested_min: 50000,
      suggested_max: 115500,
    },
  ],
  sample_rows: [{ salary: 55000 }],
};

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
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
});

// ─── Step 1: upload ─────────────────────────────────────────────────────────

describe("AdminDatasetWizardPage — upload step", () => {
  it("renders the upload form with the submit button disabled until a file is selected", () => {
    const { getByTestId } = renderWizard();
    const submit = getByTestId("wizard-upload-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
  });

  it("transitions to the infer step on a successful upload", async () => {
    const uploadSpy = vi
      .spyOn(adminApi, "uploadDataset")
      .mockResolvedValue(UPLOAD_RESPONSE);
    // Stub infer too so the InferStep's auto-mutation doesn't dangle.
    vi.spyOn(adminApi, "inferDatasetSchema").mockImplementation(
      () => new Promise(() => undefined),
    );

    const { getByTestId, findByTestId } = renderWizard();
    const file = new File(["a,b\n1,2"], "employees.csv", {
      type: "text/csv",
    });
    fireEvent.change(getByTestId("wizard-upload-input"), {
      target: { files: [file] },
    });
    fireEvent.click(getByTestId("wizard-upload-submit"));

    await findByTestId("wizard-infer-step");
    expect(uploadSpy).toHaveBeenCalledTimes(1);
  });

  it("renders an error banner when the upload fails", async () => {
    vi.spyOn(adminApi, "uploadDataset").mockRejectedValue({
      error: "file_too_large",
      message: "upload exceeded the 10-byte limit",
      details: { max_bytes: 10 },
      request_id: "rq-1",
    });

    const { getByTestId, findByTestId } = renderWizard();
    const file = new File(["x".repeat(100)], "big.csv", { type: "text/csv" });
    fireEvent.change(getByTestId("wizard-upload-input"), {
      target: { files: [file] },
    });
    fireEvent.click(getByTestId("wizard-upload-submit"));

    const err = await findByTestId("wizard-upload-error");
    expect(err.textContent ?? "").toContain("upload exceeded");
  });
});

// ─── Step 2 → 3: infer success ──────────────────────────────────────────────

describe("AdminDatasetWizardPage — infer step", () => {
  it("auto-runs inferDatasetSchema and transitions to the configure step", async () => {
    vi.spyOn(adminApi, "uploadDataset").mockResolvedValue(UPLOAD_RESPONSE);
    const inferSpy = vi
      .spyOn(adminApi, "inferDatasetSchema")
      .mockResolvedValue(INFER_RESPONSE);

    const { getByTestId, findByTestId } = renderWizard();
    fireEvent.change(getByTestId("wizard-upload-input"), {
      target: {
        files: [new File(["a"], "employees.csv", { type: "text/csv" })],
      },
    });
    fireEvent.click(getByTestId("wizard-upload-submit"));

    await findByTestId("wizard-configure-step");
    // Inference fires exactly once when the InferStep mounts.
    expect(inferSpy).toHaveBeenCalledTimes(1);
    expect(inferSpy).toHaveBeenCalledWith("abc");
  });

  it("shows the retry button when inference fails", async () => {
    vi.spyOn(adminApi, "uploadDataset").mockResolvedValue(UPLOAD_RESPONSE);
    vi.spyOn(adminApi, "inferDatasetSchema").mockRejectedValue({
      error: "inference_failed",
      message: "DuckDB couldn't read the uploaded file",
      details: {},
      request_id: "rq-2",
    });

    const { getByTestId, findByTestId } = renderWizard();
    fireEvent.change(getByTestId("wizard-upload-input"), {
      target: {
        files: [new File(["a"], "employees.csv", { type: "text/csv" })],
      },
    });
    fireEvent.click(getByTestId("wizard-upload-submit"));

    await findByTestId("wizard-infer-error");
    await findByTestId("wizard-infer-retry");
  });
});

// ─── Step 3 → 4: register ───────────────────────────────────────────────────

describe("AdminDatasetWizardPage — register step", () => {
  /** Drives the wizard from a fresh render through to the configure
   *  step with the metadata fields filled in, so the register submit
   *  button isn't blocked by client-side validation. */
  async function arriveAtConfigureWithValidForm(
    rendered: ReturnType<typeof renderWizard>,
  ): Promise<void> {
    const { getByTestId, findByTestId } = rendered;
    fireEvent.change(getByTestId("wizard-upload-input"), {
      target: {
        files: [new File(["a"], "employees.csv", { type: "text/csv" })],
      },
    });
    fireEvent.click(getByTestId("wizard-upload-submit"));
    await findByTestId("wizard-configure-step");

    // Fill the required dataset metadata. Bounds + sensitivity were
    // pre-filled from the inference response, so no column tweaks are
    // needed.
    fireEvent.change(getByTestId("wizard-dataset-id"), {
      target: { value: "employees" },
    });
    fireEvent.change(getByTestId("wizard-table-name"), {
      target: { value: "employees_view" },
    });
    fireEvent.change(getByTestId("wizard-display-name"), {
      target: { value: "Employees" },
    });
  }

  it("registers the dataset and shows the receipt with the audit event", async () => {
    vi.spyOn(adminApi, "uploadDataset").mockResolvedValue(UPLOAD_RESPONSE);
    vi.spyOn(adminApi, "inferDatasetSchema").mockResolvedValue(
      INFER_RESPONSE,
    );
    const registerSpy = vi
      .spyOn(adminApi, "registerDataset")
      .mockResolvedValue({
        dataset_id: "employees",
        table_name: "employees_view",
        parquet_path: "data/employees.parquet",
        row_count: 5,
        audit_event: "dataset_registered",
      });

    const rendered = renderWizard();
    await arriveAtConfigureWithValidForm(rendered);
    fireEvent.click(rendered.getByTestId("wizard-configure-submit"));

    const receipt = await rendered.findByTestId("wizard-registered-step");
    expect(receipt.textContent ?? "").toContain("dataset_registered");
    await waitFor(() => expect(registerSpy).toHaveBeenCalledTimes(1));
    const body = registerSpy.mock.calls[0][0];
    expect(body.upload_id).toBe("abc");
    expect(body.dataset_id).toBe("employees");
    expect(body.table_name).toBe("employees_view");
  });

  it("renders bounds_violation inline and stays on the configure step", async () => {
    vi.spyOn(adminApi, "uploadDataset").mockResolvedValue(UPLOAD_RESPONSE);
    vi.spyOn(adminApi, "inferDatasetSchema").mockResolvedValue(
      INFER_RESPONSE,
    );
    vi.spyOn(adminApi, "registerDataset").mockRejectedValue({
      error: "bounds_violation",
      message: "salary exceeds configured max",
      details: { violations: ["salary above bound"] },
      request_id: "rq-3",
    });

    const rendered = renderWizard();
    await arriveAtConfigureWithValidForm(rendered);
    fireEvent.click(rendered.getByTestId("wizard-configure-submit"));

    const err = await rendered.findByTestId("wizard-configure-error");
    expect(err.textContent ?? "").toContain("salary exceeds configured max");
    // Wizard must NOT advance to the receipt step on a bounds error.
    expect(rendered.queryByTestId("wizard-registered-step")).toBeNull();
  });
});
