import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Popover } from "@/components/ui/popover";

function rect(left: number, right: number): DOMRect {
    return { left, right, top: 0, bottom: 10, width: right - left, height: 10, x: left, y: 0, toJSON: () => ({}) } as DOMRect;
}

function renderInClippedArea(align: "start" | "end") {
    render(
        <div data-testid="clip" style={{ overflowX: "auto" }}>
            <Popover align={align} label="Help" trigger={(props) => <button type="button" {...props}>Info</button>}>
                <p>Details</p>
            </Popover>
        </div>,
    );
}

describe("Popover position", () => {
    afterEach(() => vi.restoreAllMocks());

    it("flips an end-aligned panel to start when the clipping area would cut it off", () => {
        vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
            if (this.getAttribute("data-testid") === "clip") return rect(300, 1200);
            if (this.getAttribute("role") === "dialog") return rect(120, 540);
            return rect(0, 0);
        });
        renderInClippedArea("end");
        fireEvent.click(screen.getByRole("button", { name: "Info" }));
        const panel = screen.getByRole("dialog", { name: "Help" });
        expect(panel.style.left).toBe("0px");
        expect(panel.style.right).toBe("auto");
    });

    it("keeps the requested side when the panel fits", () => {
        vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
            if (this.getAttribute("data-testid") === "clip") return rect(0, 1200);
            if (this.getAttribute("role") === "dialog") return rect(400, 820);
            return rect(0, 0);
        });
        renderInClippedArea("end");
        fireEvent.click(screen.getByRole("button", { name: "Info" }));
        const panel = screen.getByRole("dialog", { name: "Help" });
        expect(panel.style.left).toBe("");
        expect(panel.className).toContain("right-0");
    });
});
