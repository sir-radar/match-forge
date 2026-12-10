import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ModelAgreementFilter } from "@/components/model-agreement-filter";

describe("ModelAgreementFilter", () => {
  it("supports quick-select presets, custom 0-100% input, and clearing", () => {
    const onChange = vi.fn();
    const { rerender } = render(<ModelAgreementFilter value="" onChange={onChange} />);

    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "70%+" }));
    expect(onChange).toHaveBeenCalledWith("0.7");

    rerender(<ModelAgreementFilter value="0.7" onChange={onChange} />);
    expect(screen.getByRole("button", { name: "70%+" })).toHaveAttribute("aria-pressed", "true");
    expect((screen.getByLabelText("Custom minimum model agreement (%)") as HTMLInputElement).value).toBe("70");

    fireEvent.change(screen.getByLabelText("Custom minimum model agreement (%)"), { target: { value: "85" } });
    expect(onChange).toHaveBeenCalledWith("0.85");

    fireEvent.change(screen.getByLabelText("Custom minimum model agreement (%)"), { target: { value: "120" } });
    expect(onChange).toHaveBeenCalledWith("1");

    fireEvent.click(screen.getByRole("button", { name: "Clear model agreement filter" }));
    expect(onChange).toHaveBeenCalledWith("");
  });
});
