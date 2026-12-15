import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { SettingsView } from "./SettingsView";
import { api } from "../lib/api";

const status = {
  runtime: "test",
  backend: "ready",
  ollama: "ready",
  models_ready: 3,
  agent_count: 2,
  pending_approvals: 0,
} as never;

beforeEach(() => {
  vi.spyOn(api, "statusDetail").mockResolvedValue(status);
  vi.spyOn(api, "settings").mockResolvedValue({ config: { test: true } } as never);
  vi.spyOn(api, "capabilities").mockResolvedValue({ mcp: [], tool_count: 4, tools: [] } as never);
});

describe("SettingsView", () => {
  it("shows the settings menu with every section", () => {
    render(<SettingsView />);
    for (const label of [
      "General",
      "Appearance",
      "Models",
      "Connections",
      "Plugins",
      "Skills",
      "Advanced",
      "About",
    ]) {
      expect(screen.getByRole("button", { name: label })).toBeInTheDocument();
    }
  });

  it("switches sections without closing the window", () => {
    render(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "Appearance" }));
    expect(screen.getByRole("button", { name: "Appearance" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByText(/Switch to/i)).toBeInTheDocument();
  });

  it("names the author on the About section", () => {
    render(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "About" }));
    expect(screen.getByText(/Digvijay Dhepe \(lucifer5051\)/)).toBeInTheDocument();
  });

  it("keeps the raw configuration editor in Advanced", async () => {
    render(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(await screen.findByLabelText("Configuration JSON")).toBeInTheDocument();
  });
});
