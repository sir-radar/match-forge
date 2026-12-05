package app

import (
	"context"
	"crypto/sha1" //nolint:gosec // UUID version 5 is defined over SHA-1 (RFC 9562).
	"fmt"
	"strings"

	"github.com/jackc/pgx/v5"
)

// productNamespace is football.product.domain.PRODUCT_NAMESPACE.
var productNamespace = [16]byte{
	0x49, 0x44, 0xb0, 0x82, 0x91, 0x3a, 0x4b, 0x04, 0x9c, 0x42, 0x76, 0x37, 0x4f, 0xf3, 0xd8, 0x40,
}

// productStableID matches football.product.domain.stable_id(kind, *parts).
func productStableID(kind string, parts ...string) string {
	normalized := make([]string, len(parts))
	for index, part := range parts {
		normalized[index] = strings.Join(strings.Fields(strings.ToLower(part)), " ")
	}
	hash := sha1.New() //nolint:gosec // see import
	hash.Write(productNamespace[:])
	hash.Write([]byte(kind + "|" + strings.Join(normalized, "|")))
	sum := hash.Sum(nil)
	sum[6] = sum[6]&0x0f | 0x50
	sum[8] = sum[8]&0x3f | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", sum[0:4], sum[4:6], sum[6:8], sum[8:10], sum[10:16])
}

// officialProviderCode is the provider an official publisher's results use
// (product/official_results.py, _source_snapshot).
func officialProviderCode(publisher string) string {
	code := "official_" + publisher
	if len(code) > 63 {
		code = code[:63]
	}
	return code
}

// admitOfficialProvider records, in the activation's transaction, the TRUST
// decision the first owner-approved activation of an official-source scope makes
// for its official_<publisher> provider (CONDITIONAL, FULL/FULL, citing the
// activation event). The owner routine registers the provider when no import has
// yet, and leaves a provider past NEW_PROVIDER unchanged.
func admitOfficialProvider(ctx context.Context, transaction pgx.Tx, publisher, scope, to string) error {
	_, err := transaction.Exec(ctx, `SELECT football.official_source_admin_admit_provider($1,$2,$3,$4)`,
		publisher, scope, to, productStableID("provider", officialProviderCode(publisher)))
	return err
}
