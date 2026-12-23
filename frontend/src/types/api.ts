export interface HealthResponse {
  status: string
}

export interface SystemStatsResponse {
  cpu_percent: number
  memory_rss_bytes: number
  memory_percent: number
  smb_bytes_transferred_total: number
  timestamp: number
}

export interface FfmpegInfo {
  available: boolean
  version: string | null
  path: string | null
}

export interface HardwareAccelInfo {
  qsv: boolean
  vaapi: boolean
}

export interface HardwareDecodeInfo {
  qsv: boolean
  vaapi: boolean
}

export interface DatabaseInfo {
  status: string
  schema_version: number | null
}

export type JobStatus = 'queued' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled'
export type JobItemStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'skipped'
export type LogLevel = 'debug' | 'info' | 'warning' | 'error'

export interface JobSummary {
  id: string
  job_type: string
  scope_type: string
  scope_ref: string | null
  scope_label: string | null
  status: JobStatus
  parameters: Record<string, unknown>
  started_at: string | null
  finished_at: string | null
  summary_message: string | null
  total_items: number | null
  failed_item_count: number
  interrupted: boolean
  created_at: string
  updated_at: string
}

export interface JobItem {
  id: string
  job_id: string
  file_id: string | null
  item_key: string | null
  status: JobItemStatus
  step_name: string | null
  message: string | null
  started_at: string | null
  finished_at: string | null
  output_ref: string | null
  progress_pct: number | null
}

export interface LogEvent {
  id: string
  job_id: string | null
  file_id: string | null
  level: LogLevel
  event_type: string
  message: string
  payload: Record<string, unknown> | null
  created_at: string
}

export interface QueueInfo {
  current_job: JobSummary | null
}

export interface SourceSummary {
  id: string
  name: string
  protocol: string
  root_path: string
  last_scan_at: string | null
}

export interface PlatformInfo {
  windows: boolean
}

export interface AppInfoResponse {
  app_version: string
  platform: PlatformInfo
  source: SourceSummary | null
  database: DatabaseInfo
  queue: QueueInfo
  ffmpeg: FfmpegInfo
  hardware_accel: HardwareAccelInfo
  hardware_decode: HardwareDecodeInfo
}

export type SourceProtocol = 'local' | 'smb' | 'webdav'

export interface SourceConfig {
  id: string
  name: string
  protocol: string
  host: string | null
  port: number | null
  root_path: string
  direct_access_enabled: boolean
  verify_ssl: boolean
  is_active: boolean
  created_at: string
  updated_at: string
  last_connected_at: string | null
  last_scan_at: string | null
}

export interface TestConnectionResult {
  ok: boolean
  message: string | null
}

export interface SourceStatus {
  ok: boolean
  message: string | null
  direct_access_enabled: boolean
  direct_access_active: boolean | null
}

export interface SmbLockStatus {
  held: boolean
  held_since: string | null
  seconds_held: number | null
  description: string | null
  /** Threads queued behind the current holder. */
  waiters: number
  /**
   * Threads stranded on a lock a previous "release lock" retired. They stay
   * stuck for the life of the process — pressing the button again cannot
   * reach them, only a backend restart can.
   */
  orphaned_waiters: number
  /** Configured number of parallel SMB connections (1 = single shared one). */
  pool_size?: number
  /** Connections busy right now; the NAS is saturated only at `busy_lanes >= pool_size`. */
  busy_lanes?: number
}

export interface PreviewCacheStats {
  size_bytes: number
  file_count: number
}

export interface SavedSource extends SourceConfig {
  preview_cache: PreviewCacheStats
}

export interface DirectoryStatus {
  total_supported_files: number
  converted_count: number
  preview_count: number
  conversion_complete: boolean
  preview_complete: boolean
  total_size_bytes: number
  top_variant_tags: VariantTag[]
}

export interface FolderTagSummary {
  tag_id: string
  display_name: string
  color: string
  usage_count: number
}

export interface TreeNode {
  path: string
  name: string
  status?: DirectoryStatus
  top_tags?: FolderTagSummary[]
  children: TreeNode[]
}

export interface DirectoryEntry {
  path: string
  name: string
  status?: DirectoryStatus
  top_tags?: FolderTagSummary[]
  has_folder_preview: boolean
  folder_preview_generated_at?: string | null
  is_favorite: boolean
  has_subdirectories?: boolean
}

export interface FavoriteDirectory {
  path: string
  name: string
}

export interface VariantTag {
  param: 'dimension' | 'crf' | 'codec'
  value: number | string
}

export interface FileTagSummary {
  tag_id: string
  display_name: string
  color: string
  score: number
  provider_name: string | null
  model_name: string | null
}

export interface FileEntry {
  id: string
  file_name: string
  extension: string
  size_bytes: number
  modified_at: string | null
  is_video_supported: boolean
  is_image_supported: boolean
  has_preview_asset: boolean
  preview_generated_at?: string | null
  converted_at: string | null
  tagged_at: string | null
  is_variant: boolean
  is_original: boolean
  duration_seconds: number | null
  variant_tags?: VariantTag[]
  ai_tags?: FileTagSummary[]
}

/** `POST /api/directories/refresh`: result of re-listing one folder on the source. */
export interface DirectoryRefreshResponse {
  status: 'updated' | 'unchanged' | 'skipped'
  reason: string | null
  added: number
  removed: number
  changed: number
  dirs_added: number
  dirs_removed: number
  file_count: number
  total_size_bytes: number
  elapsed_ms: number
}

export interface DirectoryChildrenResponse {
  path: string
  directories: DirectoryEntry[]
  files: FileEntry[]
}

export type ConversionMode = 'production' | 'test'

// Saved photo recompression parameters (GET/POST/PUT /api/image-profiles).
export interface ImageProfile {
  id: string
  name: string
  is_default: boolean
  max_dimension: number | null
  quality: number
  progressive: boolean
  created_at: string
  updated_at: string
}

// POST /api/image-tune/run: one rendered variant of a photo.
export interface ImageTuneVariant {
  index: number
  max_dimension: number | null
  quality: number
  progressive: boolean
  width: number
  height: number
  size_bytes: number
}

export interface ImageTuneRunResponse {
  session_id: string
  original: { width: number; height: number }
  variants: ImageTuneVariant[]
}

// POST /api/image-tune/apply
export interface ImageTuneApplyResponse {
  relative_path: string
  file_name: string
  size_bytes: number
  source_size_bytes: number
  width: number
  height: number
}

export interface ConversionProfileUsage {
  files: number
  last_used_at: string | null
}

export interface ConversionProfile {
  id: string
  name: string
  is_default: boolean
  video_codec: string
  container: string
  max_dimension: number | null
  crf: number
  drop_audio: boolean
  hardware_accel: string
  preset: string
  extra_encoder_args: Record<string, unknown> | null
  created_at: string
  updated_at: string
}

export interface VariantOverride {
  max_dimension?: number
  crf?: number
  video_codec?: string
  preset?: string
  hardware_accel?: string
}

// A short comparison clip of the tuning window (`tune-preview_*` file).
export interface TunePreviewClip {
  file_id: string
  relative_path: string
  file_name: string
  size_bytes: number
}

// GET /api/tune-previews/leftovers: clips no live tuning window owns.
export interface TunePreviewLeftovers {
  count: number
  total_bytes: number
  sample: string[]
}

// The conversion marker stored inside the file's own metadata (`va_conversion`).
export interface ConversionMarker {
  profile: string | null
  codec: string | null
  encoder: string | null
  crf: number | null
  preset: string | null
  hardware_accel: string | null
  audio: 'copy' | 'drop' | string | null
  max_dimension: number | null
  extra_args: string | null
  at: string | null
  // Parameters reconstructed from the database profile after the fact.
  stamped: boolean
  // Conversion was tried but ignored for saving too little.
  skipped: boolean
  saved_percent: number | null
  needed_percent: number | null
}

export interface FileMediaInfo {
  width: number | null
  height: number | null
  aspect_ratio: string | null
  video_codec: string | null
  format_name: string | null
  duration: number | null
  bit_rate: number | null
  conversion_profile: ConversionProfile | null
  conversion_marker: ConversionMarker | null
  probe_failed: boolean
}

// POST /api/files/{id}/refresh: file fields re-read from the source plus a
// fresh media-info probe.
export interface FileRefreshResponse {
  file: Pick<FileEntry, 'size_bytes' | 'modified_at' | 'converted_at'>
  media_info: FileMediaInfo
}

export type TimelineFlow = 'row' | 'column' | 'shuffle'

export interface EnlargedTile {
  row: number
  col: number
  span: 2 | 3
}

export interface LayoutTile {
  row: number
  col: number
  span: number
  type: 'small' | 'enlarged'
}

export interface PreviewLayoutPreset {
  id: string
  name: string
  grid_rows: number
  grid_cols: number
  canvas_width: number
  canvas_height: number
  timeline_flow: TimelineFlow
  identity_diversity_enabled: boolean
  layout_definition: EnlargedTile[]
  is_builtin: boolean
  is_default: boolean
  created_at: string
  updated_at: string
}

export type AnimatedSourceMode = 'frame' | 'clip'
export type AnimatedTransition = 'cut' | 'crossfade'
export type FrameSeekMode = 'keyframe' | 'accurate'

export interface PreviewSettings {
  folder_preview_frame_count: number
  gif_max_width: number
  animated_source_mode: AnimatedSourceMode
  animated_segment_seconds: number
  animated_transition: AnimatedTransition
  frame_seek_mode: FrameSeekMode
  collage_timestamp_size: number
  updated_at: string
}

export interface LayoutPreviewResponse {
  grid_rows: number
  grid_cols: number
  tiles: LayoutTile[]
  frame_count: number
}

export interface Tag {
  id: string
  tag_key: string
  display_name: string
  is_active: boolean
  is_ai_vocabulary: boolean
  is_user_defined: boolean
  sort_order: number
  color: string
  // Optional explanation sent to the model next to the tag name in the
  // tagging prompt ("" when none).
  description: string
  created_at: string
  updated_at: string
}

export interface FileTagAssignment {
  tag_id: string
  display_name: string
  color: string
  score: number
  provider_name: string | null
  model_name: string | null
  assigned_at: string
  is_user_defined: boolean
  is_ai_vocabulary: boolean
}

// Playback screen's one-tap AI tagging (`GET /api/files/{id}/quick-tag`);
// `unseen` = a finished run whose result the viewer has not opened yet.
export interface QuickTagState {
  status: 'idle' | 'running' | 'done' | 'error'
  unseen: boolean
  tag_count: number
  error: string | null
  provider_type: ProviderType | null
  model_name: string | null
}

export interface TaggingSettings {
  sample_frame_count: number
  combine_into_collage: boolean
  top_tag_count: number
  // Minimum model score (0-100) for a tag to be kept; 0 = no minimum.
  min_tag_score: number
  image_resolution: number
  request_timeout_seconds: number
  // Provider entry used by the playback screen's AI tag button; null = the
  // first enabled entry.
  quick_tag_provider_entry_id: string | null
  updated_at: string
}

export type ProviderType = 'openrouter' | 'gemini' | 'fal' | 'mistral'

export interface ProviderEntry {
  id: string
  provider_type: ProviderType
  display_name: string
  enabled: boolean
  vision_model: string | null
  text_model: string | null
  batch_enabled: boolean
  notes: string | null
  sort_order: number
  has_api_key: boolean
  key_suffix: string | null
  created_at: string
  updated_at: string
}

// One row per provider type (`GET /api/settings/providers`): the shared API
// key and the cached, at-most-daily model catalog.
export interface ProviderStatus {
  provider_type: ProviderType
  has_api_key: boolean
  key_suffix: string | null
  catalog_supported: boolean
  catalog_count: number
  fetched_at: string | null
  checked_at: string | null
  error: string | null
  legacy_key_conflict: boolean
}

export interface CatalogModel {
  model_id: string
  input_per_million: number | null
  output_per_million: number | null
}

export interface ProviderCatalog {
  provider_type: ProviderType
  models: CatalogModel[]
  fetched_at: string | null
  checked_at: string | null
  error: string | null
}

export interface TagLabRankedTag {
  tag_id: string
  display_name: string
  color: string
  score: number
  // Kept by the app's own rules (minimum score + top-N); absent from older responses.
  suggested?: boolean
}

export interface TagLabImage {
  data_url: string
  width: number
  height: number
}

export interface TagLabRunResult {
  run_id: string
  images: TagLabImage[]
  prompt: string
  raw_response: string | null
  raw_full_response: Record<string, unknown> | null
  tokens_in: number | null
  tokens_out: number | null
  estimated_cost_usd: number | null
  provider_type: ProviderType
  model_name: string | null
  tags: TagLabRankedTag[]
}

export interface TagLabPreparedResult {
  images: TagLabImage[]
  prompt: string
}

export type ModelPricingSource = 'manual' | 'openrouter_api' | 'catalog_import'

export interface ModelPricing {
  provider_type: ProviderType
  model_name: string
  input_per_million: number | null
  output_per_million: number | null
  source: ModelPricingSource
  updated_at: string
}

// Personal 1-5 star rating of a model (`GET /api/settings/model-stars`).
export interface ModelStar {
  provider_type: ProviderType
  model_name: string
  stars: number
}

export interface ModelPriceChange {
  provider_type: ProviderType
  model_name: string
  input_per_million: number
  output_per_million: number
  old_input_per_million?: number
  old_output_per_million?: number
}

// Report of the last model-list import (`GET .../provider-entries/last-import`).
export interface ModelImportReport {
  imported_at: string
  entries_added: { provider_type: ProviderType; vision_model: string | null; display_name: string }[]
  entries_existing: number
  entries_skipped: number
  prices_added: ModelPriceChange[]
  prices_changed: ModelPriceChange[]
  prices_unchanged: number
  stars_set: number
  stars_kept_local: number
  keys_set: ProviderType[]
}

export type ModelQualityLevel = 'none' | 'bad' | 'mid' | 'good'

// Single quality indicator from the user's own behaviour (`app/model_quality.py`).
// `score` is null while there is no usable data; `confidence` 0..3 is how many
// attempts stand behind it.
export interface ModelQuality {
  score: number | null
  level: ModelQualityLevel
  confidence: 0 | 1 | 2 | 3
  attempts: number
  precision: number | null
  recall: number | null
  tags_kept: number
  tags_removed: number
  tags_added: number
  bench_files: number
  ignored_runs: number
  legacy_skipped: number
}

export interface ModelStats {
  provider_type: ProviderType
  model_name: string | null
  likes: number
  dislikes: number
  runs_total: number
  applied_count: number
  not_applied_count: number
  applied_unchanged_count: number
  applied_changed_count: number
  // Outcome of the applied suggestions at tag level: suggested tags kept,
  // suggested tags taken out, tags the user added that were not suggested.
  tags_kept: number
  tags_removed: number
  tags_added: number
  // Tag tuning: average match (0..1) against the user's hand-picked tags over
  // the files this model was benchmarked on; null until it has been.
  bench_files: number
  bench_f1: number | null
  bench_precision: number | null
  bench_recall: number | null
  quality: ModelQuality
}

export interface TagDescriptionsImportReport {
  updated: string[]
  unchanged: number
  unknown: string[]
}

export interface TagBenchmarkEstimate {
  // The images and prompt every model receives (same shape as Tag Lab's prepare).
  images: { data_url: string; width: number; height: number }[]
  prompt: string
  image_count: number
  prompt_chars: number
  tokens_in: number
  tokens_out: number
}

export interface TagBenchmarkTag {
  tag_id: string
  display_name: string
  score: number
}

export interface TagBenchmarkResult {
  provider_type: ProviderType
  model_name: string
  threshold: number
  precision: number
  recall: number
  f1: number
  matched: TagBenchmarkTag[]
  extra: TagBenchmarkTag[]
  missed: TagBenchmarkTag[]
  tokens_in: number | null
  tokens_out: number | null
  cost_usd: number | null
  duration_ms: number
  // What the model wrote, and the provider's complete reply.
  raw_response: string | null
  raw_full_response: unknown
}

export interface BatchSubmission {
  id: string
  job_id: string
  provider_type: ProviderType
  model_name: string | null
  item_count: number
  status: string
  created_at: string
}

export interface ProviderUsageSummary {
  provider_type: ProviderType
  model_name: string | null
  call_count: number
  success_count: number
  total_items: number
  total_tokens_in: number | null
  total_tokens_out: number | null
  // Total spend whatever its source; the two below split it into what the
  // provider reported itself vs. what was computed from tokens x price.
  total_estimated_cost_usd: number | null
  reported_cost_usd: number | null
  estimated_cost_usd: number | null
  last_used_at: string
}

export type PlaybackMode = 'stream' | 'direct_link'

export interface PlaybackSettings {
  mode: PlaybackMode
  updated_at: string
}

export interface PlaybackInfo {
  mode: PlaybackMode
  stream_url: string
  direct_path: string
}

export interface BackupSummary {
  id: string
  filename: string
  backup_id: string
  created_at: string
  app_version: string
  schema_version: number
  source_name: string
  includes_secrets: boolean
  /** Absent in backups made before machine-specific settings were captured. */
  includes_machine_settings?: boolean
  machine_name?: string
  /** True when the backup was made on this same system (machine id). */
  machine_match: boolean
  size_bytes: number | null
}

export interface BackupSettings {
  retention_count: number
  /** Days between automatic backups; 0 = off. */
  auto_backup_interval_days: number
  updated_at: string
}

export interface PerformanceSettings {
  parallel_workers: number
  convert_workers: number
  eta_window_minutes: number
  worker_poll_seconds: number
  worker_lost_after_seconds: number
  updated_at: string
}

export interface RemoteWorker {
  id: string
  name: string
  url: string
  enabled: boolean
  position: number
  has_token: boolean
  token_suffix: string | null
}

export type RemoteWorkerState =
  | 'online'
  | 'unreachable'
  | 'unauthorized'
  | 'forbidden'
  | 'incompatible'
  | 'error'

export interface RemoteWorkerCheck {
  state: RemoteWorkerState
  message: string
  latency_ms: number | null
  info: {
    name: string
    platform: string | null
    cpu_count: number | null
    root: string
    root_ok: boolean
    ffmpeg: boolean
    hardware_accel: { qsv: boolean; vaapi: boolean } | null
    hardware_decode: { qsv: boolean; vaapi: boolean } | null
    max_tasks: number
    running: number
    queued: number
  } | null
  root: { state: 'ok' | 'mismatch' | 'missing' | 'unchecked' | 'error'; message: string; sample: string | null } | null
}

export interface SourceIoSettings {
  smb_pool_size: number
  preview_cache_enabled: boolean
  preview_cache_max_mb: number
  preview_cache_max_age_days: number
  cache_dir: string
  cache_stats: { entries: number; bytes: number }
  updated_at: string
}

export interface LogRotationSettings {
  max_bytes: number
  backup_count: number
  updated_at: string
}

export interface ResourceMonitorSettings {
  enabled: boolean
  interval_seconds: number
  updated_at: string
}

export interface ResourceHistoryPoint {
  timestamp: number
  cpu_percent: number
  memory_percent: number
  network_percent: number
}

export interface ResourceHistory {
  range_seconds: number
  network_scale_bytes_per_sec: number
  points: ResourceHistoryPoint[]
}

export interface LogFile {
  name: string
  size_bytes: number
  modified_at: number
}

export interface BackendHealthSettings {
  slow_timeout_seconds: number
  offline_timeout_seconds: number
  updated_at: string
}

export interface ConversionSettings {
  min_size_reduction_percent: number
  ffmpeg_timeout_seconds: number
  direct_write_enabled: boolean
  updated_at: string
}

export interface NetworkInfo {
  lan_addresses: string[]
  frontend_port: number
  backend_port: number
}

// Single source of truth for the theme list: both the top bar's cycle toggle
// and the Settings picker iterate this value, so adding a preset here (plus
// its icon entries and `theme.*` locale keys) surfaces it everywhere at once.
export const THEME_PRESETS = [
  'strict',
  'playful',
  'casino',
  'neon',
  'toxic',
  'cyber',
  'vivid',
  'mono',
] as const
export type ThemePreset = (typeof THEME_PRESETS)[number]

export interface InterfaceSettings {
  language: 'en' | 'ru'
  theme_preset: ThemePreset
  profile_a_saturation: number
  profile_a_blur: number
  profile_a_brightness: number
  profile_a_contrast: number
  profile_a_sepia: number
  profile_a_hue_rotate: number
  profile_b_saturation: number
  profile_b_blur: number
  profile_b_brightness: number
  profile_b_contrast: number
  profile_b_sepia: number
  profile_b_hue_rotate: number
  search_tag_limit: number
  search_file_limit: number
  search_dir_limit: number
  updated_at: string
}

// Scoped library search (user request): per-group caps for the grouped
// search suggestions/results (found-in-tags / file names / directory names).
export interface SearchLimits {
  tags: number
  files: number
  dirs: number
}

export interface DirectorySearchResponse {
  directories: DirectoryEntry[]
}

export interface SimilarFile {
  file_id: string
  relative_path: string
  file_name: string
  distance: number
  /** 0-100, derived from `distance`. */
  similarity: number
}
