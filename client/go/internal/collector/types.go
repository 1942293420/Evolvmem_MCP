package collector

type SourceSession struct {
	SessionID      string
	Tool           string // codex, dsh, kimi
	SourceFormat   string // codex-jsonl, dsh-session-jsonl-v1
	TranscriptPath string
	WorkspacePath  string
	Project        string
	FileBytes      int64
	ModTimeUTC     string
}

type SessionState struct {
	Version               int    `json:"version"`
	SessionID             string `json:"session_id"`
	Tool                  string `json:"tool,omitempty"`
	SourceFormat          string `json:"source_format,omitempty"`
	TranscriptPath        string `json:"transcript_path"`
	WorkspacePath         string `json:"workspace_path"`
	Project               string `json:"project"`
	SourceBytes           int64  `json:"source_bytes"`
	SourceFileBytes       int64  `json:"source_file_bytes"`
	SourceLastWriteUTC    string `json:"source_last_write_utc"`
	SourceOrder           int64  `json:"source_order"`
	MaxSourceOrder        int64  `json:"max_source_order"`
	CurrentSHA256         string `json:"current_sha256"`
	AnchorConfirmedSHA256 string `json:"anchor_confirmed_sha256"`
	AnchorConfirmedBytes  int64  `json:"anchor_confirmed_bytes,omitempty"`
	InFlightSHA256        string `json:"in_flight_sha256,omitempty"`
	InFlightOffset        int64  `json:"in_flight_offset,omitempty"`
	InFlightFull          bool   `json:"in_flight_full,omitempty"`
	InFlightOmitEvm3      bool   `json:"in_flight_omit_evm3,omitempty"`
	InFlightBaseSHA256    string `json:"in_flight_base_sha256,omitempty"`
	InFlightBaseBytes     int64  `json:"in_flight_base_bytes,omitempty"`
	InFlightProject       string `json:"in_flight_project,omitempty"`
	AnchorError           string `json:"anchor_error,omitempty"`
	LastSeenUTC           string `json:"last_seen_utc"`
}

type SyncSummary struct {
	Discovered    int
	Uploaded      int
	Pending       int
	PendingFailed int
	Errors        []string
	LastSyncOKUTC string
	SkippedLarge  int
}
