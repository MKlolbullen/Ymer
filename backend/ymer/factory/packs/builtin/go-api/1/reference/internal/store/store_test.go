package store

import (
	"path/filepath"
	"testing"
)

func TestDataSurvivesARestart(t *testing.T) {
	file := filepath.Join(t.TempDir(), "data.json")
	s, err := Open(file)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.Add("Kept"); err != nil {
		t.Fatal(err)
	}
	again, err := Open(file)
	if err != nil {
		t.Fatal(err)
	}
	if items := again.List(); len(items) != 1 || items[0].Name != "Kept" {
		t.Fatalf("got %+v", items)
	}
}
