import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import { PlayView } from "./PlayView";
import type { ExperimentView, StepRecord } from "./types";

vi.mock("./api");

const experiment = {
  digest: "d",
  title: "Test",
  score_space: "logit",
  has_objective: true,
  sites: [
    { id: "a", label: "Layer 0 · pass 1", layer_index: 0, pass_number: 1, point: "after" },
    { id: "b", label: "Layer 1 · pass 1", layer_index: 1, pass_number: 1, point: "after" },
  ],
  parameters: [
    {
      id: "push",
      label: "Push",
      operation: "interpolate",
      anchor: "x",
      anchor_label: "“bass”",
      sites: ["a", "b"],
      site_mode: "each",
      minimum: 0,
      maximum: 1,
      values: [0, 1],
    },
  ],
  outcomes: { fish: "Fish", tune: "Tunes" },
  relations: [],
  components: {},
  cases: [{ id: "one", split: "search", family: "", target: "Mira played.", source: null }],
} as unknown as ExperimentView;

const scores = (fish: number) => ({
  outcomes: { fish, tune: 1 },
  probabilities: { fish: 0.5, tune: 0.5 },
  outside_probability: 0,
});

const verdict = (reward: number, claimed = reward) => ({
  status: claimed === reward ? "verified" : "disputed",
  reward: claimed === reward ? reward : null,
  admissible: claimed === reward,
  claimed_reward: claimed,
  recomputed_reward: reward,
  measurements_sound: true,
  reasons: claimed === reward ? [] : ["The reward does not follow from the measurements."],
});

function step(index: number, action: Parameters<typeof api.takeStep>[1]): StepRecord {
  const strength = action.settings.push.value;
  return {
    step: index,
    at: "2030-01-01T00:00:00Z",
    actor: "person",
    action,
    error: null,
    verdict: verdict(strength),
    observation: {
      measurements: {
        before: scores(0),
        after: scores(strength),
        source: null,
        quantities: {},
        observations: {},
        top_tokens: [],
      },
      score: { reward: strength, admissible: true, components: [], constraints: [] },
    },
  } as unknown as StepRecord;
}

describe("PlayView", () => {
  let waiting: (() => void)[];
  const sent = () =>
    vi.mocked(api.takeStep).mock.calls.map(([, action]) => action.settings.push.value);

  beforeEach(() => {
    vi.clearAllMocks();
    waiting = [];
    vi.mocked(api.openSession).mockResolvedValue({
      session: { id: "s", steps: 0 },
      steps: [],
    } as unknown as Awaited<ReturnType<typeof api.openSession>>);
    vi.mocked(api.takeStep).mockImplementation(
      (_session, action) =>
        new Promise((resolve) => {
          const index = waiting.length;
          waiting.push(() => resolve(step(index, action)));
        }),
    );
  });

  it("sends one move at a time and skips moves that are already out of date", async () => {
    render(<PlayView experiment={experiment} digest="d" worker="toy" />);
    await waitFor(() => expect(waiting).toHaveLength(1));
    await act(async () => waiting[0]());

    const slider = screen.getByRole("slider", { name: "Push strength slider" });
    for (const value of ["0.2", "0.4", "0.6", "0.9"]) {
      fireEvent.change(slider, { target: { value } });
    }
    expect(sent()).toEqual([0, 0.2]);
    expect(slider).toHaveValue("0.9");
    await act(async () => waiting[1]());
    // The moves at 0.4 and 0.6 were never asked for.
    expect(sent()).toEqual([0, 0.2, 0.9]);
    await act(async () => waiting[2]());
    expect(screen.getByText("Step 3 of 3")).toBeVisible();
  });

  it("revisits a recorded step without asking the worker again", async () => {
    render(<PlayView experiment={experiment} digest="d" worker="toy" />);
    await waitFor(() => expect(waiting).toHaveLength(1));
    await act(async () => waiting[0]());
    fireEvent.click(screen.getByRole("button", { name: "Layer 1, pass 1" }));
    await act(async () => waiting[1]());

    fireEvent.change(screen.getByRole("slider", { name: "Recorded step" }), {
      target: { value: "0" },
    });
    expect(screen.getByText("Step 1 of 2")).toBeVisible();
    expect(screen.getByRole("button", { name: "Layer 0, pass 1" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(api.takeStep).toHaveBeenCalledTimes(2);
  });

  it("says what went wrong and lets you carry on", async () => {
    render(<PlayView experiment={experiment} digest="d" worker="toy" />);
    await waitFor(() => expect(waiting).toHaveLength(1));
    await act(async () => waiting[0]());
    vi.mocked(api.takeStep).mockRejectedValueOnce(new Error("The worker stopped."));
    fireEvent.click(screen.getByRole("button", { name: "Layer 1, pass 1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The worker stopped.");

    fireEvent.click(screen.getByRole("button", { name: "Layer 0, pass 1" }));
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("names a disputed reward and shows both numbers, and still shows a true zero", async () => {
    render(<PlayView experiment={experiment} digest="d" worker="toy" />);
    await waitFor(() => expect(waiting).toHaveLength(1));
    await act(async () => waiting[0]());
    expect(screen.getByRole("region", { name: "Reward" })).toHaveTextContent("0.00");
    expect(screen.queryByRole("alert")).toBeNull();

    vi.mocked(api.takeStep).mockImplementationOnce(async (_session, action) => ({
      ...step(1, action),
      verdict: verdict(-0.5, 4.5) as unknown as StepRecord["verdict"],
    }));
    fireEvent.change(screen.getByRole("slider", { name: "Push strength slider" }), {
      target: { value: "1" },
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The worker claimed +4.500000");
    expect(alert).toHaveTextContent("−0.500000");
    expect(screen.getByRole("region", { name: "Reward" })).toHaveTextContent("No usable reward");
  });

  it("does not pull someone back from an older step when a late answer arrives", async () => {
    render(<PlayView experiment={experiment} digest="d" worker="toy" />);
    await waitFor(() => expect(waiting).toHaveLength(1));
    await act(async () => waiting[0]());
    fireEvent.click(screen.getByRole("button", { name: "Layer 1, pass 1" }));
    await act(async () => waiting[1]());
    fireEvent.click(screen.getByRole("button", { name: "Layer 0, pass 1" }));
    fireEvent.change(screen.getByRole("slider", { name: "Recorded step" }), {
      target: { value: "0" },
    });
    await act(async () => waiting[2]());
    expect(screen.getByText("Step 1 of 3")).toBeVisible();
  });
});
