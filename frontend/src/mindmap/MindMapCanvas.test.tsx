import { act, cleanup, render } from "@testing-library/react";
import { NodeChangeset, type Node, type ReactFlowProps } from "@xyflow/react";
import { afterEach, expect, test, vi } from "vitest";

import { MindMapCanvas } from "./MindMapCanvas";
import type { MindNode } from "./model";

const flow = vi.hoisted(() => ({ render: vi.fn<(props: ReactFlowProps) => void>() }));

vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  return {
    ...actual,
    ReactFlowProvider: ({ children }: { children: React.ReactNode }) => children,
    ReactFlow: (props: ReactFlowProps) => {
      flow.render(props);
      return null;
    },
    useReactFlow: () => ({}),
  };
});

afterEach(() => {
  cleanup();
  flow.render.mockClear();
});

const nodes: MindNode[] = [
  { id: "root", label: "Root", parent: null, x: 0, y: 0, color: null, pageId: null },
  { id: "child", label: "Child", parent: "root", x: 100, y: 20, color: null, pageId: null },
  { id: "leaf", label: "Leaf", parent: "child", x: 200, y: 40, color: null, pageId: null },
];

function currentFlow() {
  const call = flow.render.mock.lastCall;
  if (!call) throw new Error("React Flow did not render");
  return call[0];
}

function changeNodes(changes: NodeChangeset<Node>) {
  const onNodesChange = currentFlow().onNodesChange;
  if (!onNodesChange) throw new Error("Missing node-change handler");
  act(() => onNodesChange(changes));
}

test("node changes preserve controlled selection and measurements while moving the subtree", () => {
  const onMove = vi.fn();
  const { rerender } = render(<MindMapCanvas nodes={nodes} selectedId="root" readOnly={false} onMove={onMove} />);
  changeNodes(new NodeChangeset<Node>([
    { type: "select", id: "root", selected: false },
    { type: "select", id: "child", selected: true },
    { type: "dimensions", id: "child", dimensions: { width: 180, height: 50 } },
    { type: "position", id: "child", position: { x: 110, y: 25 } },
  ]));

  expect(currentFlow().nodes?.find((node) => node.id === "root")?.selected).toBe(true);
  expect(currentFlow().nodes?.find((node) => node.id === "child")).toMatchObject({
    selected: false,
    position: { x: 110, y: 25 },
    measured: { width: 180, height: 50 },
  });
  expect(onMove).toHaveBeenCalledWith([
    { id: "child", x: 110, y: 25 },
    { id: "leaf", x: 210, y: 45 },
  ]);

  rerender(<MindMapCanvas nodes={nodes.map((node) => ({ ...node }))} selectedId="root" readOnly={false} onMove={onMove} />);
  expect(currentFlow().nodes?.find((node) => node.id === "child")?.measured).toEqual({ width: 180, height: 50 });
});

test("read-only node changes do not persist moves", () => {
  const onMove = vi.fn();
  render(<MindMapCanvas nodes={nodes} readOnly onMove={onMove} />);
  changeNodes(new NodeChangeset<Node>([
    { type: "position", id: "child", position: { x: 110, y: 25 } },
  ]));
  expect(onMove).not.toHaveBeenCalled();
});
