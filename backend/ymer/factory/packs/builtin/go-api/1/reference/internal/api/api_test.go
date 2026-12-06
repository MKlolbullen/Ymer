package api

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"app/internal/store"
)

func newServer(t *testing.T) http.Handler {
	t.Helper()
	st, err := store.Open("")
	if err != nil {
		t.Fatal(err)
	}
	return New(st)
}

func do(h http.Handler, method, path, body string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, path, strings.NewReader(body)))
	return rec
}

func TestHealth(t *testing.T) {
	rec := do(newServer(t), "GET", "/health", "")
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"ok"`) {
		t.Fatalf("got %d %s", rec.Code, rec.Body)
	}
}

func TestAddAndGetItem(t *testing.T) {
	h := newServer(t)
	rec := do(h, "POST", "/items", `{"name":" First "}`)
	if rec.Code != http.StatusCreated {
		t.Fatalf("got %d %s", rec.Code, rec.Body)
	}
	var item store.Item
	if err := json.Unmarshal(rec.Body.Bytes(), &item); err != nil || item.Name != "First" {
		t.Fatalf("got %+v, %v", item, err)
	}
	if rec := do(h, "GET", "/items/1", ""); rec.Code != http.StatusOK {
		t.Fatalf("got %d", rec.Code)
	}
	if rec := do(h, "GET", "/items/9", ""); rec.Code != http.StatusNotFound {
		t.Fatalf("got %d", rec.Code)
	}
}

func TestAddItemNeedsAName(t *testing.T) {
	if rec := do(newServer(t), "POST", "/items", `{"name":""}`); rec.Code != http.StatusUnprocessableEntity {
		t.Fatalf("got %d", rec.Code)
	}
}
