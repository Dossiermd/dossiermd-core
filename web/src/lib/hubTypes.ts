// Named aliases over the generated hubs contract (app/schemas/hubs.py).
// Pure types only — safe for the offline viewer to import (no api.ts/providers).
import type { Schemas } from "./schema";

export type Hub = Schemas["HubOut"];
export type HubSummary = Schemas["HubSummaryOut"];
export type HubCreate = Schemas["HubCreate"];
export type HubUpdate = Schemas["HubUpdate"];
export type HubTemplate = Schemas["HubTemplateOut"];
export type HubSeries = Schemas["HubSeriesOut"];
export type HubWindow = Schemas["HubWindow"];
export type SeriesRef = Schemas["SeriesRef"];
export type HubTile = Hub["tiles"][number];
export type TileKind = HubTile["kind"];
export type HubDataRequest = Schemas["HubDataRequest"];
export type HubData = Schemas["HubDataOut"];
export type TileResult = Schemas["TileResult"];
export type TileStatus = TileResult["status"];
export type TileReason = NonNullable<TileResult["reason"]>;
export type SeriesData = Schemas["SeriesData"];
export type SeriesPayload = Schemas["SeriesPayload"];
export type StatData = Schemas["StatData"];
export type CorrelationData = Schemas["CorrelationData"];
export type CompareData = Schemas["CompareData"];
export type HubSharePreview = Schemas["HubSharePreviewOut"];
export type HubShare = Schemas["HubShareOut"];
