// Package store keeps the app's data in memory and, when given a file, saves it there
// as JSON after every change.
package store

import (
	"encoding/json"
	"errors"
	"os"
	"sync"
)

// Item is one record. Replace it with the app's own records.
type Item struct {
	ID   int    `json:"id"`
	Name string `json:"name"`
}

type data struct {
	NextID int    `json:"next_id"`
	Items  []Item `json:"items"`
}

// Store is safe for use by many requests at once.
type Store struct {
	mu   sync.Mutex
	file string
	d    data
}

// Open loads file when it exists; an empty file name keeps the data in memory only.
func Open(file string) (*Store, error) {
	s := &Store{file: file, d: data{NextID: 1}}
	if file == "" {
		return s, nil
	}
	raw, err := os.ReadFile(file)
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(raw, &s.d); err != nil {
		return nil, err
	}
	return s, nil
}

// Add stores a new item and returns it with its ID.
func (s *Store) Add(name string) (Item, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	item := Item{ID: s.d.NextID, Name: name}
	s.d.NextID++
	s.d.Items = append(s.d.Items, item)
	return item, s.save()
}

// List returns every item, oldest first.
func (s *Store) List() []Item {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]Item(nil), s.d.Items...)
}

// Get finds one item.
func (s *Store) Get(id int) (Item, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, it := range s.d.Items {
		if it.ID == id {
			return it, true
		}
	}
	return Item{}, false
}

func (s *Store) save() error {
	if s.file == "" {
		return nil
	}
	raw, err := json.MarshalIndent(s.d, "", "  ")
	if err != nil {
		return err
	}
	tmp := s.file + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, s.file)
}
