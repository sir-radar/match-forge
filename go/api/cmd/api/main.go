package main

import (
	"context"
	"log/slog"
	"os"
	"os/signal"
	"syscall"

	"football-forecasting/go/api/internal/app"
)

var version = "dev"

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	config, err := app.ConfigFromEnv(version)
	if err != nil {
		logger.Error("invalid configuration", "error", err)
		os.Exit(2)
	}
	if err := app.LeaveBackgroundPriority(); err != nil {
		logger.Warn("could not leave the background priority band", "error", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	pool, err := app.NewDatabasePool(ctx, config)
	if err != nil {
		logger.Error("open database", "error", err)
		os.Exit(1)
	}
	defer pool.Close()

	syncRunner := app.NewCommandSyncRunner(ctx, pool, config.RepoRoot, logger)
	syncRunner.LiveRunDeadline = config.LiveSyncMaxRuntime
	application := app.NewWithSyncRunner(
		config,
		logger,
		app.NewDependencyReadiness(config, pool),
		app.NewPostgresProductStore(pool),
		syncRunner,
	)
	if err := application.Run(ctx); err != nil {
		logger.Error("api stopped", "error", err)
		os.Exit(1)
	}
}
