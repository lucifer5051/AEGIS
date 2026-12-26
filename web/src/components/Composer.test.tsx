import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Composer } from "./Composer";
import { useApp } from "../store/appStore";

const models = [{ model_id: "qwen3.5:4b", display_name: "Qwen 3.5 4B", status: "READY" }];

describe("Composer", () => {
  const send = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    send.mockClear();
    useApp.setState({ send, streaming: false } as never);
  });

  it("keeps send disabled until there is text", async () => {
    const user = userEvent.setup();
    render(<Composer models={models} activeModel="qwen3.5:4b" />);

    const button = screen.getByRole("button", { name: "Send message" });
    expect(button).toBeDisabled();

    await user.type(screen.getByLabelText("Message SAGE"), "Summarise this file");
    expect(button).toBeEnabled();
  });

  it("sends on Enter and keeps Shift+Enter for a newline", async () => {
    const user = userEvent.setup();
    render(<Composer models={models} activeModel="qwen3.5:4b" />);

    const area = screen.getByLabelText("Message SAGE");
    await user.type(area, "first line");
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(send).not.toHaveBeenCalled();
    await user.type(area, "second line");
    await user.keyboard("{Enter}");

    expect(send).toHaveBeenCalledTimes(1);
    expect(send.mock.calls[0][0]).toBe("first line\nsecond line");
    expect(send.mock.calls[0][1]).toBe("qwen3.5:4b");
    expect(area).toHaveValue("");
  });

  it("swaps send for stop while a response streams", () => {
    useApp.setState({ streaming: true } as never);
    render(<Composer models={models} activeModel="qwen3.5:4b" />);

    expect(screen.getByRole("button", { name: "Stop generating" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    // A request typed during a run is queued, not blocked, so the field stays usable.
    expect(screen.getByLabelText("Message SAGE")).toBeEnabled();
  });

  it("shows the model picker state when nothing is detected", () => {
    render(<Composer models={[]} activeModel="unavailable" />);
    expect(screen.getByRole("option", { name: "no models detected" })).toBeInTheDocument();
  });
});
