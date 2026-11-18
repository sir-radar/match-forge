package storage

import (
	"context"
	"errors"
	"strings"
	"testing"
)

func TestParseDockerVolumesJoinsSizesLabelsAndContainers(t *testing.T) {
	df := []byte(`[{"Name":"football-forecasting_postgres-data","Labels":"com.docker.compose.project=football-forecasting,com.docker.compose.volume=postgres-data","Links":"1","Size":"13.18GB"},
 {"Name":"0b43","Labels":"com.docker.volume.anonymous=","Links":"0","Size":"82.46MB"},
 {"Name":"shared","Labels":"","Links":"2","Size":"191B"},
 {"Name":"unmeasured","Labels":"com.docker.volume.anonymous=","Size":"N/A"}]`)
	ps := []byte(`{"Names":"football-forecasting-postgres-1","Mounts":"football-forecasting_postgres-data"}
{"Names":"b","Mounts":"shared,/Users/x/bind"}

{"Names":"a","Mounts":"shared"}
`)
	volumes, err := parseDockerVolumes(df, ps)
	must(t, err)
	expect(t, len(volumes) == 4, "volumes: %+v", volumes)
	first := volumes[0]
	expect(t, first.Name == "football-forecasting_postgres-data" && !first.Anonymous && *first.SizeBytes == 13_180_000_000 &&
		strings.Join(first.Containers, ",") == "football-forecasting-postgres-1", "largest volume: %+v", first)
	expect(t, volumes[1].Name == "0b43" && volumes[1].Anonymous && *volumes[1].SizeBytes == 82_460_000 && len(volumes[1].Containers) == 0, "anonymous volume: %+v", volumes[1])
	expect(t, volumes[2].Name == "shared" && strings.Join(volumes[2].Containers, ",") == "a,b", "containers must be sorted: %+v", volumes[2])
	expect(t, volumes[3].SizeBytes == nil && volumes[3].Anonymous, "an unmeasured size stays unknown: %+v", volumes[3])
	unused := unusedAnonymous(volumes)
	expect(t, len(unused) == 2 && unused[0].Name == "0b43" && unused[1].Name == "unmeasured", "unused anonymous: %+v", unused)
	expect(t, dockerVolumeBytes(volumes) == 13_180_000_000+82_460_000+191, "total")

	_, err = parseDockerVolumes([]byte("not json"), nil)
	expect(t, err != nil, "a malformed listing must fail, not report zero volumes")
	_, err = parseDockerVolumes([]byte("[]"), []byte("{"))
	expect(t, err != nil, "a malformed container listing must fail")
}

func TestParseDockerSize(t *testing.T) {
	for value, want := range map[string]int64{"0B": 0, "191B": 191, "1.5kB": 1500, "82.46MB": 82_460_000, "2TB": 2e12} {
		got := parseDockerSize(value)
		expect(t, got != nil && *got == want, "%s parsed as %v", value, got)
	}
	for _, value := range []string{"N/A", "", "12XB", "-1B"} {
		expect(t, parseDockerSize(value) == nil, "%q must stay unknown", value)
	}
}

func TestDockerVolumeFindings(t *testing.T) {
	size := int64(5_000_000_000)
	c := &maintenanceContext{volumes: []DockerVolume{{Name: "orphan", Anonymous: true, SizeBytes: &size, Containers: []string{}},
		{Name: "kept", Anonymous: true, SizeBytes: &size, Containers: []string{"db"}}}}
	must(t, c.dockerVolumeUsage(context.Background()))
	expect(t, len(c.findings) == 1 && c.findings[0].Severity == SeverityInfo && *c.findings[0].Count == 2 && *c.findings[0].Bytes == 2*size,
		"volume accounting: %+v", c.findings)

	failed := &maintenanceContext{volumesErr: errors.New("engine unreachable")}
	must(t, failed.dockerVolumeUsage(context.Background()))
	expect(t, failed.findings[0].Severity == SeverityWarning && strings.Contains(failed.findings[0].Message, "engine unreachable"),
		"an unreadable engine must warn: %+v", failed.findings)
}
