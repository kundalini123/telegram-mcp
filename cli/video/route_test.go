package main

import "testing"

func TestCurrentAppID(t *testing.T) {
	id, err := currentAppID([]byte(`{"schema":1,"data":{"current":{"current":true,"app_id":42},"others":[{"app_id":77}]}}`))
	if err != nil || id != 42 {
		t.Fatalf("unexpected app id %v, %v", id, err)
	}
	for _, raw := range []string{
		`{}`, `not JSON`,
		`{"schema":1,"data":{"others":[{"app_id":77}]}}`,
		`{"schema":1,"data":{"current":{"current":false,"app_id":42}}}`,
		`{"schema":1,"data":{"current":{"current":true,"app_id":0}}}`,
	} {
		if _, err := currentAppID([]byte(raw)); err == nil {
			t.Fatal("accepted an invalid session")
		}
	}
}

func TestMediaAppUsesConfiguredAccount(t *testing.T) {
	st := &accountState{acc: Account{AppID: 42, AppHash: "example"}}
	id, hash, err := newApp().mediaApp(t.Context(), st, runParams{auth: authUser})
	if err != nil || id != 42 || hash != "example" {
		t.Fatal("configured app was not preserved")
	}
}
