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
