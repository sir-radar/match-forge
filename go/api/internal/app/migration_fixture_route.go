package app

import (
	"context"

	"github.com/jackc/pgx/v5"
)

type productQuerier interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
	QueryRow(context.Context, string, ...any) pgx.Row
}

// SQL permits a V2 route only during an approved isolated, currently leased trial.
func fixtureServingRelation(ctx context.Context, querier productQuerier) (string, error) {
	var installed bool
	if err := querier.QueryRow(ctx, `SELECT to_regprocedure('football.resolution_fixture_route()') IS NOT NULL`).Scan(&installed); err != nil {
		return "", err
	}
	if !installed {
		return fixtureRouteRelation("LEGACY")
	}
	var route string
	if err := querier.QueryRow(ctx, `SELECT football.resolution_fixture_route()`).Scan(&route); err != nil {
		return "", err
	}
	return fixtureRouteRelation(route)
}
func fixtureRouteRelation(route string) (string, error) {
	switch route {
	case "LEGACY":
		// Served fixtures plus every unresolved hidden copy, each with its reason.
		return "football.product_visible_fixtures", nil
	case "V2":
		// The same contract over the V2 read model; V2 never reintroduces suppression.
		return "football.fixture_visible_read_model", nil
	default:
		return "", errProductUnavailable
	}
}

func validateFixtureRoute(ctx context.Context, querier productQuerier, relation string, queryErr error) error {
	if queryErr != nil {
		return queryErr
	}
	if relation != "football.fixture_visible_read_model" {
		return nil
	}
	current, err := fixtureServingRelation(ctx, querier)
	if err != nil {
		return err
	}
	if current != relation {
		return errProductUnavailable
	}
	return nil
}
