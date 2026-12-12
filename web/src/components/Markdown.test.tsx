import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Markdown } from "./Markdown";

describe("Markdown", () => {
  it("renders headings, lists, tables and links", () => {
    render(
      <Markdown
        text={[
          "## Result",
          "",
          "- first step",
          "- second step",
          "",
          "| file | status |",
          "| --- | --- |",
          "| notes.md | written |",
          "",
          "[Open docs](https://example.com)",
        ].join("\n")}
      />,
    );

    expect(screen.getByRole("heading", { name: "Result" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "written" })).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open docs" });
    expect(link).toHaveAttribute("href", "https://example.com");
    expect(link).toHaveAttribute("rel", "noreferrer noopener");
  });

  it("gives fenced code a language label and a working copy button", async () => {
    const user = userEvent.setup();
    render(<Markdown text={"```python\nprint('sage')\n```"} />);

    expect(screen.getByText("python")).toBeInTheDocument();
    const copy = screen.getByRole("button", { name: "Copy code" });
    await user.click(copy);
    expect(await screen.findByRole("button", { name: "Copy code" })).toHaveTextContent("Copied");
  });

  it("keeps inline code inline instead of turning it into a block", () => {
    const { container } = render(<Markdown text={"Use `sage doctor` to check."} />);
    expect(container.querySelector(".code-block")).toBeNull();
    expect(screen.getByText("sage doctor").tagName).toBe("CODE");
  });
});
