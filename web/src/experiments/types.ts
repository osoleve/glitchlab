import type { components } from "../generated/api";

/** The server always writes defaults, so nothing it sends is missing. */
type Full<T> = T extends (infer Item)[]
  ? Full<Item>[]
  : T extends object
    ? { [Key in keyof T]-?: Full<Exclude<T[Key], undefined>> }
    : T;

type Schemas = {
  [Name in keyof components["schemas"]]: Full<components["schemas"][Name]>;
};

export type CaseView = Schemas["CaseView"];
export type CompileIssue = Schemas["CompileIssue"];
export type ExperimentReport = Schemas["ExperimentReport"];
export type ExperimentView = Schemas["ExperimentView"];
export type CompiledExperiment = Schemas["CompiledExperimentResponse"];
export type Measurements = Schemas["Measurements"];
export type NodeInspection = Schemas["NodeInspection"];
export type Inspection = Schemas["InspectionResponse"];
export type Observation = Schemas["ObservationReply"];
export type ParameterSetting = Schemas["ParameterSetting"];
export type ParameterView = Schemas["ParameterView"];
export type Receipt = Schemas["Receipt"];
export type RunComparison = Schemas["RunComparison"];
export type RunHistory = Schemas["ExperimentRunHistoryResponse"];
export type RunResults = Schemas["RunResults"];
export type RunSummary = Schemas["RunSummary"];
export type ScoreCard = Schemas["ScoreCard"];
export type SessionResponse = Schemas["SessionResponse"];
export type SessionSummary = Schemas["SessionSummary"];
export type SettingSummary = Schemas["SettingSummary"];
export type Settings = Record<string, ParameterSetting>;
export type StepRecord = Schemas["StepRecord"];
export type TrialRecord = Schemas["ReceiptResponse"];
export type TrialScores = Schemas["TrialScores"];
export type Verdict = Schemas["ScoreVerdict"];
export type TrialRow = Schemas["TrialRow"];
export type WorkerStatus = Schemas["WorkerStatus"];
export type Evaluation = Schemas["Evaluation"];
export type ReplayResult = Schemas["ReplayResponse"];

/** What the canvas asks for when a button on an Experiment card is pressed. */
export type ExperimentAction = "play" | "run" | "payload" | "results";

export interface TokenView {
  id: number;
  text: string;
}

export interface SideView {
  text: string;
  tokens: TokenView[];
  index: number | null;
}

export interface CasesView {
  count: number;
  split: string;
  family: string;
  cases: { target: SideView; source: SideView | null }[];
}

export interface ModelSite {
  layer_index: number;
  passes: number[];
  points: string[];
  positions: string;
}

export interface ModelView {
  ref: string;
  label: string;
  description: string;
  simulated: boolean;
  checkpoint_digest: string;
  width: number;
  layers: number;
  passes: number;
  repeated_layers: number[];
  vocabulary_size: number;
  points: { id: string; label: string; description: string }[];
  sites: ModelSite[];
  notes: string[];
}

export interface WordsView {
  title: string;
  words: { text: string; pieces: string[] }[];
}

export interface ObjectiveView {
  relations: {
    a: string;
    b: string;
    goal: string;
    amount: number;
    weight: number;
    term_weight: number;
  }[];
  penalties: { quantity: string; weight: number }[];
}
