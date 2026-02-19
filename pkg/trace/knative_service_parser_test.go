package trace

import (
	"testing"

	"github.com/stretchr/testify/assert"
)

func TestConvertKnativeYAMLToDirigentMetadata(t *testing.T) {
	cfg := ConvertKnativeYamlToDirigentMetadata("test_data/service.yaml")

	assert.Equal(t, cfg.Image, "docker.io/cvetkovic/dirigent_trace_function:latest")
	assert.Equal(t, cfg.Port, 80)
	assert.Equal(t, cfg.Protocol, "tcp")
	assert.Equal(t, cfg.ScalingUpperBound, 200)
	assert.Equal(t, cfg.ScalingLowerBound, 10)
	assert.Equal(t, cfg.IterationMultiplier, uint64(102))
	assert.Equal(t, cfg.IOPercentage, 50)
}
