package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net/mail"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type ChangeInput struct {
	ConnectionRef  string `json:"connectionRef"`
	Apply          bool   `json:"apply,omitempty"`
	ExpectedState  string `json:"expectedState,omitempty"`
	PlanHash       string `json:"planHash,omitempty"`
	IdempotencyKey string `json:"idempotencyKey,omitempty"`
}
type contactInput struct {
	ChangeInput
	AddressBookID string `json:"addressBookId"`
	ContactID     string `json:"contactId,omitempty"`
	FullName      string `json:"fullName"`
	Email         string `json:"email"`
}
type subscriptionInput struct {
	ChangeInput
	CalendarID string `json:"calendarId"`
}
type collaborationProjection struct {
	Account, Origin, Kind, Capability, ID, Book, Name, Email string
}
type projectionObject map[string]any
type projectionResource struct {
	ID             string
	MyRights       struct{ MayReadItems, MayWrite bool }
	IsSubscribed   bool
	AddressBookIDs map[string]bool
	Name           *struct{ Full string }
	Emails         map[string]struct{ Address string }
}

func (s *server) contactsWrite(ctx context.Context, _ *mcp.CallToolRequest, in contactInput) (*mcp.CallToolResult, any, error) {
	addr, e := mail.ParseAddress(in.Email)
	if e != nil || addr.Address != in.Email || strings.TrimSpace(in.FullName) == "" || in.AddressBookID == "" {
		return nil, nil, errors.New("business name, email and addressBookId required")
	}
	id, c, e := s.projectionClient(ctx, in.ConnectionRef, "contacts.read", "contacts.write")
	if e != nil {
		return nil, nil, e
	}
	p := collaborationProjection{Account: c.access.AccountID, Origin: c.base.String(), Kind: "ContactCard", Capability: collaborationContacts, ID: in.ContactID, Book: in.AddressBookID, Name: in.FullName, Email: in.Email}
	out, e := s.project(ctx, id, projectionJMAP{c}, p, in.ChangeInput)
	return nil, out, e
}
func (s *server) calendarSubscribe(ctx context.Context, _ *mcp.CallToolRequest, in subscriptionInput) (*mcp.CallToolResult, any, error) {
	if in.CalendarID == "" {
		return nil, nil, errors.New("calendarId required")
	}
	id, c, e := s.projectionClient(ctx, in.ConnectionRef, "calendar.read", "calendar.subscribe")
	if e != nil {
		return nil, nil, e
	}
	p := collaborationProjection{Account: c.access.AccountID, Origin: c.base.String(), Kind: "Calendar", Capability: collaborationCalendars, ID: in.CalendarID}
	out, e := s.project(ctx, id, projectionJMAP{c}, p, in.ChangeInput)
	return nil, out, e
}
func (p collaborationProjection) get(ctx context.Context, c projectionCaller, kind, id string) (projectionResource, string, error) {
	ids := []string{}
	if id != "" {
		ids = append(ids, id)
	}
	args := projectionObject{"accountId": p.Account, "ids": ids}
	if kind == "ContactCard" {
		args["properties"] = []string{"id", "addressBookIds", "name", "emails"}
	}
	raw, e := c.Call(ctx, p.Capability, kind+"/get", args)
	if e != nil {
		return projectionResource{}, "", e
	}
	var r struct {
		AccountID, State string
		List             []projectionResource
	}
	if json.Unmarshal(raw, &r) != nil || r.AccountID != p.Account || r.State == "" || len(r.List) != len(ids) || id != "" && r.List[0].ID != id {
		return projectionResource{}, "", errors.New("resource inaccessible or state unavailable")
	}
	if id == "" {
		return projectionResource{}, r.State, nil
	}
	return r.List[0], r.State, nil
}
func (p collaborationProjection) matches(r projectionResource) bool {
	if p.Kind == "Calendar" {
		return r.IsSubscribed
	}
	return len(r.AddressBookIDs) == 1 && r.AddressBookIDs[p.Book] && r.Name != nil && r.Name.Full == p.Name && r.Emails["work"].Address == p.Email
}
func projectionFingerprint(parts ...any) string {
	b, _ := json.Marshal(parts)
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

type projectionCaller interface {
	Call(context.Context, string, string, projectionObject) (json.RawMessage, error)
}
type projectionJMAP struct{ c *collaborationDataClient }

func (a projectionJMAP) Call(ctx context.Context, capability, method string, args projectionObject) (json.RawMessage, error) {
	result, e := a.c.jmap(ctx, capability, method, args)
	if e != nil {
		return nil, e
	}
	return json.Marshal(result)
}
func (s *server) projectionClient(ctx context.Context, ref, read, write string) (identity, *collaborationDataClient, error) {
	id, e := collaborationCaller(ctx)
	if e != nil {
		return id, nil, e
	}
	c, e := s.resolveCollaboration(ctx, id, ref)
	if e != nil {
		return id, nil, e
	}
	for _, scope := range []string{read, write} {
		if e := c.require(scope); e != nil {
			return id, nil, e
		}
	}
	return id, c, nil
}
func (s *server) project(ctx context.Context, id identity, c projectionCaller, p collaborationProjection, in ChangeInput) (map[string]any, error) {
	if !in.Apply {
		return p.run(ctx, c, in)
	}
	if len(in.IdempotencyKey) < 8 || len(in.IdempotencyKey) > 128 || in.ExpectedState == "" || in.PlanHash != projectionFingerprint(in.ConnectionRef, p, in.ExpectedState) {
		return nil, errors.New("repeat preview inputs with planHash, expectedState and 8-128 character idempotencyKey")
	}
	return s.applyCollaborationWrite(ctx, id, in.IdempotencyKey, in.PlanHash, func() (map[string]any, error) { return p.run(ctx, c, in) })
}
func (p collaborationProjection) run(ctx context.Context, c projectionCaller, in ChangeInput) (map[string]any, error) {
	if p.Kind == "ContactCard" {
		book, _, e := p.get(ctx, c, "AddressBook", p.Book)
		if e != nil {
			return nil, e
		}
		if !book.MyRights.MayWrite {
			return nil, errors.New("address book is not writable")
		}
	}
	current, state, e := p.get(ctx, c, p.Kind, p.ID)
	if e != nil {
		return nil, e
	}
	if p.Kind == "Calendar" && !current.MyRights.MayReadItems {
		return nil, errors.New("calendar not readable")
	}
	if p.Kind == "ContactCard" && p.ID != "" && (len(current.AddressBookIDs) != 1 || !current.AddressBookIDs[p.Book]) {
		return nil, errors.New("contact outside selected address book")
	}
	if !in.Apply {
		return projectionObject{"id": p.ID, "expectedState": state, "planHash": projectionFingerprint(in.ConnectionRef, p, state), "noOp": p.matches(current)}, nil
	}
	if state != in.ExpectedState {
		return nil, errors.New("state changed; preview again")
	}
	id := p.ID
	if !p.matches(current) {
		id, e = p.submit(ctx, c, current, state)
		if e != nil {
			return nil, e
		}
		actual, _, err := p.get(ctx, c, p.Kind, id)
		if err != nil || !p.matches(actual) {
			return nil, errors.New("write not verified; reconcile before retry")
		}
	}
	return projectionObject{"id": id, "verified": true, "noOp": p.matches(current)}, nil
}
func (p collaborationProjection) submit(ctx context.Context, c projectionCaller, r projectionResource, state string) (string, error) {
	args := projectionObject{"accountId": p.Account, "ifInState": state}
	email := projectionObject{"address": p.Email, "contexts": projectionObject{"work": true}}
	name := projectionObject{"full": p.Name}
	switch {
	case p.Kind == "Calendar":
		args["update"] = projectionObject{p.ID: projectionObject{"isSubscribed": true}}
	case p.ID == "":
		args["create"] = projectionObject{"card": projectionObject{"@type": "Card", "version": "1.0", "uid": "urn:re8ch:" + projectionFingerprint(p.Account, p.Book, strings.ToLower(p.Email)), "addressBookIds": projectionObject{p.Book: true}, "name": name, "emails": projectionObject{"work": email}}}
	default:
		patch := projectionObject{}
		if r.Name == nil {
			patch["name"] = name
		} else {
			patch["name/full"] = p.Name
		}
		if r.Emails == nil {
			patch["emails"] = projectionObject{"work": email}
		} else if _, exists := r.Emails["work"]; exists {
			patch["emails/work/address"] = p.Email
		} else {
			patch["emails/work"] = email
		}
		args["update"] = projectionObject{p.ID: patch}
	}
	raw, e := c.Call(ctx, p.Capability, p.Kind+"/set", args)
	if e != nil {
		return "", e
	}
	var out struct {
		AccountID string
		Created   map[string]projectionResource
		Updated   map[string]json.RawMessage
	}
	if json.Unmarshal(raw, &out) == nil && out.AccountID == p.Account {
		if p.ID == "" && out.Created["card"].ID != "" {
			return out.Created["card"].ID, nil
		}
		if _, ok := out.Updated[p.ID]; p.ID != "" && ok {
			return p.ID, nil
		}
	}
	return "", errors.New("provider did not confirm write; refresh state")
}
