package trace

import (
	"encoding/json"
	"os"
	"strings"

	log "github.com/sirupsen/logrus"
	"github.com/vhive-serverless/loader/pkg/common"
)

type FunctionMetadataParser struct {
	directoryPath string
	functions     []*common.Function
	yamlPath      string
	platform      string
}

func NewFunctionMetadataParser(directoryPath string, functions []*common.Function, yamlPath string, platform string) *FunctionMetadataParser {
	return &FunctionMetadataParser{
		directoryPath: directoryPath,
		functions:     functions,
		yamlPath:      yamlPath,
		platform:      platform,
	}
}

func readInvocationMetadataJSON(traceFile string, platform string) *[]common.FunctionMetadata {
	if !strings.Contains(platform, common.PlatformDirigent) {
		return nil
	}

	log.Infof("Parsing Dirigent metadata: %s", traceFile)

	data, err := os.ReadFile(traceFile)
	if err != nil {
		log.Error("Failed to read Dirigent trace file.")
		return nil
	}

	var metadata []common.FunctionMetadata
	err = json.Unmarshal(data, &metadata)
	if err != nil {
		log.Fatal("Failed to parse trace runtime specification.")
	}

	return &metadata
}

func (dmp *FunctionMetadataParser) Parse() {
	path := dmp.directoryPath + "/dirigent.json"
	metadata := readInvocationMetadataJSON(path, dmp.platform)

	var metadataByHashFunction map[string]*common.FunctionMetadata
	if metadata != nil {
		metadataByHashFunction = createDirigentMetadataMap(metadata)
	}

	for _, function := range dmp.functions {
		if metadata != nil {
			function.FunctionMetadata = metadataByHashFunction[function.InvocationStats.HashFunction]
		} else if strings.Contains(strings.ToLower(dmp.platform), common.PlatformKnative) {
			// values are not used for Knative so they are irrelevant
			function.FunctionMetadata = ConvertKnativeYamlToDirigentMetadata(dmp.yamlPath)
		}
	}
}
