package main

type managedCustodyFence struct {
	AuthorizationID   string `json:"authorizationId"`
	Version           int64  `json:"version"`
	UserID            string `json:"userId"`
	RuntimeUID        string `json:"runtimeUID"`
	ProviderSandboxID string `json:"providerSandboxId"`
	CustodyRef        string `json:"custodyRef"`
}

type managedCustodyMeta struct {
	managedCustodyFence
	State                 string `json:"state"`
	LoginStarted          *bool  `json:"loginStarted"`
	ExpectedEmail         string `json:"expectedEmail"`
	OrganizationRef       string `json:"organizationRef"`
	LoginMethod           string `json:"loginMethod"`
	AgentManaged          bool   `json:"agentManaged"`
	CreatedAt             string `json:"createdAt"`
	Deadline              string `json:"deadline"`
	StandingGrantUntil    string `json:"standingGrantUntil"`
	ExpiresAt             string `json:"expiresAt"`
	GrantExpiresAt        string `json:"grantExpiresAt"`
	AuthorizationPlanHash string `json:"authorizationPlanHash,omitempty"`
	Purpose               string `json:"purpose"`
	ActorUserID           string `json:"actorUserId"`
	PlanHash              string `json:"planHash,omitempty"`
	PlanUntil             string `json:"planUntil,omitempty"`
	PreviousRevision      string `json:"previousRevision,omitempty"`
	PreviousPlanHash      string `json:"previousPlanHash,omitempty"`
	PreviousExpiresAt     string `json:"previousExpiresAt,omitempty"`
	RuntimeGeneration     string `json:"runtimeGeneration,omitempty"`
	Revision              string `json:"revision,omitempty"`
	SessionID             string `json:"sessionId,omitempty"`
	LeaseUntil            string `json:"leaseUntil,omitempty"`
	RefreshCeiling        string `json:"refreshCeiling,omitempty"`
	RecoveryFrom          string `json:"recoveryFrom,omitempty"`
}

// Only custody observations, never the SQL metadata envelope, are submitted
// as evidence. SQL checks the exact extras for each operation under row lock.
type managedCustodyEvidence struct {
	managedCustodyFence
	State                string `json:"state"`
	RuntimeGeneration    string `json:"runtimeGeneration"`
	PlanHash             string `json:"planHash,omitempty"`
	ExpiresAt            string `json:"expiresAt,omitempty"`
	PreviousRevision     string `json:"previousRevision,omitempty"`
	PreviousPlanHash     string `json:"previousPlanHash,omitempty"`
	PreviousExpiresAt    string `json:"previousExpiresAt,omitempty"`
	Revision             string `json:"revision,omitempty"`
	SessionID            string `json:"sessionId,omitempty"`
	FencedThroughVersion *int64 `json:"fencedThroughVersion,omitempty"`
	KnownSessionsClosed  *bool  `json:"knownSessionsClosed,omitempty"`
}
