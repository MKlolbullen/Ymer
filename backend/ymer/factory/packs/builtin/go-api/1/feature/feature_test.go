package features

import "testing"

func Test_{{name}}(t *testing.T) {
	if got := {{name}}(); got["ready"] != true {
		t.Fatalf("got %v", got)
	}
}
