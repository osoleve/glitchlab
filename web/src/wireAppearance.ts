import type { ValueType, WireColor, WirePresentation, WorkflowEdge, WorkflowNode } from "./types";

export const WIRE_COLOR_VALUES: Record<WireColor, string> = {
  slate: "#6b7d73",
  amber: "#b9790a",
  cyan: "#1b8a99",
  teal: "#138759",
  violet: "#7a55a8",
  coral: "#d9532f",
  blue: "#2b70b3",
  rose: "#b5437f",
};

export const WIRE_COLOR_OPTIONS: Array<{ value: WireColor; label: string }> = [
  { value: "slate", label: "Slate" },
  { value: "amber", label: "Amber" },
  { value: "cyan", label: "Cyan" },
  { value: "teal", label: "Teal" },
  { value: "violet", label: "Violet" },
  { value: "coral", label: "Coral" },
  { value: "blue", label: "Blue" },
  { value: "rose", label: "Rose" },
];

export function wireColorForValueType(valueType: ValueType): WireColor {
  switch (valueType) {
    case "text":
    case "template":
      return "amber";
    case "number":
    case "boolean":
      return "cyan";
    case "collection":
    case "dataset":
      return "teal";
    case "endpoint":
    case "model":
    case "completion":
      return "violet";
    case "glitchling":
    case "gaggle":
    case "corruption":
      return "coral";
    case "file":
    case "cases":
    case "site":
      return "blue";
    case "checkpoint":
      return "violet";
    case "edit":
    case "direction":
    case "experiment":
      return "amber";
    case "outcome":
    case "measurement":
      return "teal";
    case "criterion":
    case "objective":
    case "constraint":
      return "rose";
    default:
      return "slate";
  }
}

export function wireValueType(edge: WorkflowEdge, nodes: readonly WorkflowNode[]): ValueType {
  const source = nodes.find((node) => node.id === edge.source);
  const sourcePort = source?.data.definition.outputs.find(
    (port) => port.name === edge.sourceHandle,
  );
  if (sourcePort) return sourcePort.type;
  const target = nodes.find((node) => node.id === edge.target);
  return (
    target?.data.definition.inputs.find((port) => port.name === edge.targetHandle)?.type ?? "any"
  );
}

export function wireAppearance(
  edge: WorkflowEdge,
  nodes: readonly WorkflowNode[],
  wires: readonly WirePresentation[],
): { valueType: ValueType; colorName: WireColor; color: string } {
  const valueType = wireValueType(edge, nodes);
  const colorName =
    wires.find((wire) => wire.edgeId === edge.id)?.color ?? wireColorForValueType(valueType);
  return { valueType, colorName, color: WIRE_COLOR_VALUES[colorName] };
}
