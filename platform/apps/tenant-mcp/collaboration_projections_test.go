package main

import (
	"context"
	"encoding/json"
	"testing"
)

type projectionFake struct {
	t                       *testing.T
	subscribed, stale, fail bool
	writes                  int
	card                    string
}

func (f *projectionFake) Call(_ context.Context, _ string, m string, args projectionObject) (json.RawMessage, error) {

	if args["accountId"] != "a" {
		f.t.Fatal("wrong account")
	}
	state := "s"
	if f.stale {
		state = "s2"
	}
	out := projectionObject{"accountId": "a", "state": state}
	switch m {
	case "AddressBook/get":
		out["list"] = []projectionObject{{"id": "book", "myRights": projectionObject{"mayWrite": true}}}
	case "ContactCard/get":
		if len(args["ids"].([]string)) > 0 {
			out["list"] = []projectionObject{{"id": "x", "addressBookIds": projectionObject{f.card: true}, "name": projectionObject{"full": "Example"}, "emails": projectionObject{"work": projectionObject{"address": "x@example.org"}}}}
		}
	case "Calendar/get":
		out["list"] = []projectionObject{{"id": "x", "myRights": projectionObject{"mayReadItems": true}, "isSubscribed": f.subscribed}}
	case "Calendar/set", "ContactCard/set":
		f.writes++
		if args["ifInState"] != "s" {
			f.t.Fatal("missing state guard")
		}
		if m == "Calendar/set" {
			patch := args["update"].(projectionObject)["x"].(projectionObject)
			if len(patch) != 1 || patch["isSubscribed"] != true {
				f.t.Fatal("unexpected patch")
			}
			f.subscribed = !f.fail
			out["updated"] = projectionObject{"x": nil}
		} else if changes, ok := args["update"].(projectionObject); ok {
			patch := changes["x"].(projectionObject)
			if len(patch) != 2 || patch["emails/work/address"] != "x@example.org" || patch["name/full"] != "Example" {
				f.t.Fatal("must preserve unrelated card attributes")
			}
			out["updated"] = projectionObject{"x": nil}
		} else {
			obj := args["create"].(projectionObject)["card"].(projectionObject)
			if obj["addressBookIds"].(projectionObject)["book"] != true || obj["uid"] == nil {
				f.t.Fatal("wrong card")
			}
			out["created"] = projectionObject{"card": projectionObject{"id": "x"}}
		}
	default:
		f.t.Fatal(m)
	}
	return json.Marshal(out)
}
func TestProjection(t *testing.T) {
	calendar := collaborationProjection{Kind: "Calendar", Capability: collaborationCalendars, Account: "a", ID: "x"}
	contact := collaborationProjection{Kind: "ContactCard", Capability: collaborationContacts, Account: "a", Name: "Example", Email: "x@example.org", Book: "book"}
	for _, test := range []struct {
		name   string
		p      collaborationProjection
		writes int
		fail   bool
	}{
		{"subscribe", calendar, 1, false}, {"noop", calendar, 0, false}, {"stale", calendar, 0, true}, {"badReadBack", calendar, 1, true}, {"create", contact, 1, false}, {"changed", contact, 0, true},
	} {
		t.Run(test.name, func(t *testing.T) {
			s := testServer(t)
			f := &projectionFake{t: t, card: "book", subscribed: test.name == "noop", fail: test.name == "badReadBack"}
			in := ChangeInput{ConnectionRef: "b"}
			p := test.p
			preview, e := s.project(t.Context(), identity{Tenant: "team", Subject: "alice"}, f, p, in)
			if e != nil || f.writes != 0 {
				t.Fatal(e)
			}
			in.Apply = true
			in.ExpectedState = preview["expectedState"].(string)
			in.PlanHash = preview["planHash"].(string)
			in.IdempotencyKey = "job-0000001"
			f.stale = test.name == "stale"
			if test.name == "changed" {
				p.Email = "changed@example.org"
			}
			for range 2 {
				result, e := s.project(t.Context(), identity{Tenant: "team", Subject: "alice"}, f, p, in)
				if (e != nil) != test.fail || !test.fail && result["verified"] != true || f.writes != test.writes {
					t.Fatal(e, result, f.writes)
				}
			}
		})
	}
	contact.ID = "x"
	if _, e := testServer(t).project(t.Context(), identity{Tenant: "team", Subject: "alice"}, &projectionFake{t: t, card: "other"}, contact, ChangeInput{}); e == nil {
		t.Fatal("accepted different book")
	}
}

func TestCollaborationProjectionScopes(t *testing.T) {
	for _, pair := range [][2]string{{"contacts.read", "contacts.write"}, {"calendar.read", "calendar.subscribe"}} {
		if _, _, e := collaborationScopes([]string{pair[1]}); e == nil {
			t.Fatal("write without read")
		}
		if _, _, e := collaborationScopes(pair[:]); e != nil {
			t.Fatal(e)
		}
	}
}

func TestContactPatchPreservesOtherFields(t *testing.T) {
	f := &projectionFake{t: t}
	p := collaborationProjection{Kind: "ContactCard", Account: "a", Capability: collaborationContacts, ID: "x", Name: "Example", Email: "x@example.org"}
	var original projectionResource
	if err := json.Unmarshal([]byte(`{"name":{"full":"Old"},"emails":{"work":{"address":"old@example.org"},"home":{"address":"home@example.org"}}}`), &original); err != nil {
		t.Fatal(err)
	}
	if id, err := p.submit(t.Context(), f, original, "s"); err != nil || id != "x" {
		t.Fatal(err)
	}
}
