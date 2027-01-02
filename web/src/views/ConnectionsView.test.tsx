import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { ConnectionsView } from "./ConnectionsView";
import { api } from "../lib/api";

const base = {
  state: "not_connected" as const,
  detail: "No WhatsApp session is saved yet.",
  paired: false,
  process_running: false,
  qr: "",
  simulation: false,
  auth_dir: "C:/session",
  log_tail: [],
  contacts: [],
  max_contacts: 12,
  bridge_ready: true,
  node_available: true,
};

describe("ConnectionsView", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("shows the real not-connected state and the ban risk", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue(base);
    render(<ConnectionsView />);

    expect(await screen.findByText("Not connected")).toBeInTheDocument();
    expect(screen.getByText(/can get a WhatsApp account banned/i)).toBeInTheDocument();
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
  });

  it("shows the pairing code while waiting for a QR scan", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue({
      ...base,
      state: "waiting_for_qr",
      process_running: true,
      qr: "████ ▄▄ ████",
    });
    render(<ConnectionsView />);

    expect(await screen.findByText("Waiting for QR")).toBeInTheDocument();
    expect(screen.getByLabelText("WhatsApp pairing code")).toHaveTextContent("████");
  });

  it("labels simulation mode so fake traffic never looks real", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue({
      ...base,
      state: "simulation",
      simulation: true,
      detail: "Simulated traffic only.",
    });
    render(<ConnectionsView />);

    expect(await screen.findByText("Simulation")).toBeInTheDocument();
    expect(screen.getByText(/Nothing is sent to WhatsApp/i)).toBeInTheDocument();
  });

  it("shows Google Workspace proof details and setup help without pretending to be connected", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue(base);
    vi.spyOn(api, "browserosStatus").mockRejectedValue(new Error("offline"));
    const status = vi.spyOn(api, "googleWorkspaceStatus").mockResolvedValue({
      state: "connected",
      label: "Connected",
      detail: "Proven with a harmless read.",
      read_only: true,
      services: ["Calendar", "Gmail"],
      email: "owner@example.com",
      last_checked: "2027-01-02T10:00:00Z",
      tool_count: 17,
    });
    vi.spyOn(api, "googleWorkspaceTest").mockResolvedValue({
      state: "error",
      label: "Error",
      detail: "Enable the Google Calendar API.",
      read_only: true,
      services: ["Gmail"],
      email: "owner@example.com",
      last_checked: "",
      tool_count: 17,
    });
    render(<ConnectionsView />);

    expect(await screen.findByText("owner@example.com")).toBeInTheDocument();
    expect(screen.getByText(/Calendar, Gmail/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /test connection/i })).toBeEnabled();
    expect(screen.getAllByRole("button", { name: /disconnect/i })[0]).toBeEnabled();
    expect(screen.getByText(/Gmail API/i)).toBeInTheDocument();
    expect(screen.getByText(/Google Calendar API/i)).toBeInTheDocument();
    expect(screen.getByText(/Google Drive API/i)).toBeInTheDocument();
    expect(screen.getByText(/Google Docs API/i)).toBeInTheDocument();
    expect(screen.getByText(/Google Sheets API/i)).toBeInTheDocument();
    expect(screen.getByText(/Desktop/i)).toBeInTheDocument();
    expect(screen.getByText(/GOOGLE_OAUTH_CLIENT_ID/)).toBeInTheDocument();
    expect(screen.getByText(/GOOGLE_OAUTH_CLIENT_SECRET/)).toBeInTheDocument();
    expect(screen.getByText(/USER_GOOGLE_EMAIL/)).toBeInTheDocument();
    expect(screen.getByText(/7 days/i)).toBeInTheDocument();
    expect(screen.queryByText(/secret value/i)).not.toBeInTheDocument();

    const { fireEvent } = await import("@testing-library/react");
    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    expect(await screen.findByText("Enable the Google Calendar API.")).toBeInTheDocument();
    expect(status).toHaveBeenCalled();
  });

  it("shows waiting for sign-in and ready-to-connect states", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue(base);
    vi.spyOn(api, "browserosStatus").mockRejectedValue(new Error("offline"));
    vi.spyOn(api, "googleWorkspaceStatus").mockResolvedValue({
      state: "waiting_for_sign_in",
      label: "Waiting for sign-in",
      detail: "Sign-in opened in BrowserOS neo.",
      read_only: true,
      services: [],
      email: "",
      last_checked: "",
      tool_count: 17,
    });
    const { unmount } = render(<ConnectionsView />);
    expect(await screen.findByText("Waiting for sign-in")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^connect$/i })[0]).toBeDisabled();
    unmount();

    vi.spyOn(api, "googleWorkspaceStatus").mockResolvedValue({
      state: "sign_in_needed",
      label: "Ready to connect",
      detail: "Press Connect.",
      read_only: true,
      services: [],
      email: "",
      last_checked: "",
      tool_count: 17,
    });
    render(<ConnectionsView />);
    expect(await screen.findByText("Ready to connect")).toBeInTheDocument();
  });

  it("lets the owner number be entered before any contact exists", async () => {
    vi.spyOn(api, "whatsappStatus").mockResolvedValue({ ...base, owner_set: false, owner_jid: "" });
    const saveOwner = vi
      .spyOn(api, "whatsappSetOwner")
      .mockResolvedValue({ ...base, owner_set: true, owner_jid: "91987*****10", owner_saved: true });
    render(<ConnectionsView />);

    const input = await screen.findByLabelText("Owner WhatsApp number");
    expect(screen.getByText(/Saved masked: not set/i)).toBeInTheDocument();

    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.change(input, { target: { value: "919876543210" } });
    fireEvent.click(screen.getByRole("button", { name: /save owner number/i }));
    await waitFor(() => expect(saveOwner).toHaveBeenCalledWith("919876543210"));
  });
});
