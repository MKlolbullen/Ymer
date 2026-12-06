// Command server serves the {{app}} API.
package main

import (
	"log/slog"
	"net/http"
	"os"
	"time"

	"app/internal/api"
	"app/internal/store"
)

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	st, err := store.Open(os.Getenv("DATA_FILE"))
	if err != nil {
		slog.Error("could not open the data file", "err", err)
		os.Exit(1)
	}
	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           api.New(st),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      15 * time.Second,
	}
	slog.Info("serving {{app}}", "port", port)
	if err := srv.ListenAndServe(); err != nil {
		slog.Error("server stopped", "err", err)
		os.Exit(1)
	}
}
