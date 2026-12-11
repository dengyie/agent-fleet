package protocol

import "encoding/json"

// AccountSlotExplicit distinguishes the real default profile (slot zero) from
// the legacy omitted-slot behavior. Non-zero slots already carry their presence
// in the value. Keep the marker as well as the numeric zero on the wire so both
// Go and field-presence-aware consumers preserve the same intent.
func (a SessionStartArgs) MarshalJSON() ([]byte, error) {
	type plain SessionStartArgs
	var slot *int
	if a.AccountSlotExplicit || a.AccountSlot != 0 {
		slot = &a.AccountSlot
	}
	return json.Marshal(struct {
		plain
		AccountSlot *int `json:"account_slot,omitempty"`
	}{plain: plain(a), AccountSlot: slot})
}

func (a *SessionStartArgs) UnmarshalJSON(data []byte) error {
	type plain SessionStartArgs
	var decoded struct {
		plain
		AccountSlot *int `json:"account_slot"`
	}
	if err := json.Unmarshal(data, &decoded); err != nil {
		return err
	}
	*a = SessionStartArgs(decoded.plain)
	if decoded.AccountSlot != nil {
		a.AccountSlot = *decoded.AccountSlot
		a.AccountSlotExplicit = a.AccountSlotExplicit || a.AccountSlot == 0
	}
	return nil
}

func (a SessionSendArgs) MarshalJSON() ([]byte, error) {
	type plain SessionSendArgs
	var slot *int
	if a.AccountSlotExplicit || a.AccountSlot != 0 {
		slot = &a.AccountSlot
	}
	return json.Marshal(struct {
		plain
		AccountSlot *int `json:"account_slot,omitempty"`
	}{plain: plain(a), AccountSlot: slot})
}

func (a *SessionSendArgs) UnmarshalJSON(data []byte) error {
	type plain SessionSendArgs
	var decoded struct {
		plain
		AccountSlot *int `json:"account_slot"`
	}
	if err := json.Unmarshal(data, &decoded); err != nil {
		return err
	}
	*a = SessionSendArgs(decoded.plain)
	if decoded.AccountSlot != nil {
		a.AccountSlot = *decoded.AccountSlot
		a.AccountSlotExplicit = a.AccountSlotExplicit || a.AccountSlot == 0
	}
	return nil
}
