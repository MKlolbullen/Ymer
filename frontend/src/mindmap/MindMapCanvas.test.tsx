import { act, cleanup, render } from "@testing-library/react";
import { NodeChangeset, ReactFlow, type ReactFlowProps } from "@xyflow/react";
import { afterEach, expect, test, vi } from "vitest";

import { MindMapCanvas } from "./MindMapCanvas";
import { ROOT_ID, type MindNode } from "./model";

vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  return { ...actual, ReactFlow: vi.fn((_props: ReactFlowProps) => null) };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const nodes: MindNode[] = [
  { id: ROOT_ID, parent: null, label: "Root", x: 0, y: 0, color: null, pageId: null },
  { id: "branch", parent: ROOT_ID, label: "Branch", x: 100, y: 50, color: "blue", pageId: null },
  { id: "leaf", parent: "branch", label: "Leaf", x: 200, y: 80, color: null, pageId: null },
];

function flowProps() {
  const call = vi.mocked(ReactFlow).mock.lastCall;
  if (!call) throw new Error("ReactFlow was not rendered");
  return call[0];
}

test("applies measurements and positions without replacing controlled selection, and moves descendants", () => {
  const onMove = vi.fn();
  render(<MindMapCanvas nodes={nodes} readOnly={false} selectedId="branch" onMove={onMove} />);
  const changes = new NodeChangeset([
    { type: "select", id: "branch", selected: false },
    { type: "select", id: "leaf", selected: true },
    { type: "dimensions", id: "branch", dimensions: { width: 150, height: 45 } },
    { type: "position", id: "branch", position: { x: 120, y: 60 }, dragging: true },
  ]);
  act(() => flowProps().onNodesChange!(changes));
  const rendered = flowProps().nodes!;
  expect(rendered.find((node) => node.id === "branch")).toMatchObject({
    selected: true, measured: { width: 150, height: 45 }, position: { x: 120, y: 60 }, dragging: true,
  });
  expect(rendered.find((node) => node.id === "leaf")?.selected).toBe(false);
  expect(onMove).toHaveBeenCalledOnce();
  expect(onMove).toHaveBeenCalledWith([
    { id: "branch", x: 120, y: 60 },
    { id: "leaf", x: 220, y: 90 },
  ]);
});

test("read-only changes update flow measurements without persisting movement", () => {
  const onMove = vi.fn();
  render(<MindMapCanvas nodes={nodes} readOnly onMove={onMove} />);
  const changes = new NodeChangeset([
    { type: "dimensions", id: "branch", dimensions: { width: 150, height: 45 } },
    { type: "position", id: "branch", position: { x: 120, y: 60 } },
  ]);
  act(() => flowProps().onNodesChange!(changes));
  expect(flowProps().nodes!.find((node) => node.id === "branch")?.measured).toEqual({ width: 150, height: 45 });
  expect(onMove).not.toHaveBeenCalled();
});
