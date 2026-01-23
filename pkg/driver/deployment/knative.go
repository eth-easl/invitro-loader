package deployment

import (
	"bytes"
	"fmt"
	"math"
	"os/exec"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"

	"github.com/go-cmd/cmd"
	log "github.com/sirupsen/logrus"
	"github.com/vhive-serverless/loader/pkg/common"
	"github.com/vhive-serverless/loader/pkg/config"
)

const (
	bareMetalLbGateway = "10.200.3.4.sslip.io" // Address of the bare-metal load balancer.
	namespace          = "default"
)

var (
	urlRegex = regexp.MustCompile("at URL:\nhttp://([^\n]+)")
)

type ServiceMeshType int

const (
	NoServiceMesh ServiceMeshType = iota
	IstioServiceMesh
	LinkerdServiceMesh
)

type knativeDeployer struct{}

type knativeDeploymentConfiguration struct {
	IsPartiallyPanic  bool
	EndpointPort      int
	AutoscalingMetric string
}

func newKnativeDeployer() *knativeDeployer {
	return &knativeDeployer{}
}

func newKnativeDeployerConfiguration(cfg *config.Configuration) knativeDeploymentConfiguration {
	return knativeDeploymentConfiguration{
		IsPartiallyPanic:  cfg.LoaderConfiguration.IsPartiallyPanic,
		EndpointPort:      cfg.LoaderConfiguration.EndpointPort,
		AutoscalingMetric: cfg.LoaderConfiguration.AutoscalingMetric,
	}
}

func convertServiceMesh(system string) ServiceMeshType {
	switch strings.ToLower(system) {
	case "istio":
		return IstioServiceMesh
	case "linkerd":
		return LinkerdServiceMesh
	default:
		return NoServiceMesh
	}
}

func (*knativeDeployer) Deploy(cfg *config.Configuration) {
	knativeConfig := newKnativeDeployerConfiguration(cfg)

	applyPerClusterPolicies(convertServiceMesh(cfg.LoaderConfiguration.ServiceMesh), cfg.Functions)

	queue := make(chan struct{}, runtime.NumCPU()) // message queue as a sync method
	deployed := sync.WaitGroup{}
	deployed.Add(len(cfg.Functions))

	for i := 0; i < len(cfg.Functions); i++ {
		go func() {
			queue <- struct{}{}

			defer deployed.Done()
			defer func() { <-queue }()

			knativeDeploySingleFunction(
				cfg.Functions[i],
				cfg.Functions[i].YAMLPath,
				knativeConfig.IsPartiallyPanic,
				knativeConfig.EndpointPort,
				knativeConfig.AutoscalingMetric,
			)

			applyPerFunctionPolicies(convertServiceMesh(cfg.LoaderConfiguration.ServiceMesh), cfg.Functions[i])
		}()
	}

	deployed.Wait()
}

func (*knativeDeployer) Clean() {
	command := exec.Command("kn", "service", "delete", "--all")

	var out bytes.Buffer
	command.Stdout = &out

	if err := command.Run(); err != nil {
		log.Errorf("Unable to delete Knative services - %s", err)
	}
	preDepCmd := exec.Command("kubectl", "delete", "pods", "--all")
	preDepCmd.Stdout = &out
	if err := preDepCmd.Run(); err != nil {
		log.Error("Unable to clean up pre-deployment files")
	}
	preDepCmd = exec.Command("kubectl", "delete", "services", "--all")
	preDepCmd.Stdout = &out
	if err := preDepCmd.Run(); err != nil {
		log.Error("Unable to clean up pre-deployment files")
	}
}

func functionURLWithoutPort(name string) string {
	return fmt.Sprintf("%s.%s.%s", name, namespace, bareMetalLbGateway)
}

func extractAllFunctionNames(functions []*common.Function) []string {
	var result []string
	for _, function := range functions {
		result = append(result, functionURLWithoutPort(function.Name))
	}

	return result
}

func applyPerClusterPolicies(serviceMesh ServiceMeshType, functions []*common.Function) {
	if serviceMesh == IstioServiceMesh {
		executePolicy(append([]string{"./pkg/driver/istio_policies/rate_limiting/apply.sh"}, extractAllFunctionNames(functions)...))
		executePolicy([]string{"./pkg/driver/istio_policies/mutual_tls/apply.sh"})
		executePolicy([]string{"./pkg/driver/istio_policies/telemetry/apply.sh"})

		log.Infof("Finished applying per-cluster Istio policies!")
	}
}

func applyPerFunctionPolicies(serviceMesh ServiceMeshType, function *common.Function) {
	var policies [][]string
	var policiesWithDelay [][]string

	if serviceMesh == IstioServiceMesh {
		// NOTE: add the following command
		// TODO: kubectl label namespace knative-serving default istio-injection=enabled --overwrite
		// TODO: kubectl edit deployment activator -n knative-serving --------------- need to add sidecar.istio.io/inject: "true"
		// TODO: kubectl rollout restart deployment/activator -n knative-serving
		// TODO: kubectl apply -f https://raw.githubusercontent.com/istio/istio/release-1.20/samples/addons/extras/zipkin.yaml

		policies = [][]string{
			{"./pkg/driver/istio_policies/circuit_breaking/apply.sh", function.Name, functionURLWithoutPort(function.Name)},
			{"./pkg/driver/istio_policies/retry_policy/apply.sh", function.Name, functionURLWithoutPort(function.Name)},
			{"./pkg/driver/istio_policies/sidecar/apply.sh", function.Name},
		}

		policiesWithDelay = [][]string{
			{"./pkg/driver/istio_policies/allow_post_only/apply.sh", function.Name},
			{"./pkg/driver/istio_policies/jwt/apply.sh", function.Name},
		}
	} else if serviceMesh == LinkerdServiceMesh {
		policies = [][]string{
			{"./pkg/driver/linkerd_policies/allow_post_only/apply.sh", function.Name},
			{"./pkg/driver/linkerd_policies/rate_limiting/apply.sh", function.Name},
			{"./pkg/driver/linkerd_policies/retry_policy/apply.sh", function.Name},
		}
	}

	for _, policy := range policies {
		executePolicy(policy)
	}

	go func() {
		// NOTE: this is because there is a bug in Istio that drops all the requests
		<-function.FirstInvocationFired

		for _, policy := range policiesWithDelay {
			executePolicy(policy)
		}
	}()
}

func executePolicy(policy []string) {
	err := exec.Command("bash", policy...).Run()
	if err != nil {
		log.Errorf("Failed to apply Istio policy %v", policy)
		return
	}

	log.Infof("Successfully applied service mesh policy %v", policy)
}

func knativeDeploySingleFunction(function *common.Function, yamlPath string, isPartiallyPanic bool, endpointPort int, autoscalingMetric string) bool {
	panicWindow := "\"10.0\""
	panicThreshold := "\"200.0\""
	if isPartiallyPanic {
		panicWindow = "\"100.0\""
		panicThreshold = "\"1000.0\""
	}
	autoscalingTarget := 100 // default for concurrency
	if autoscalingMetric == "rps" {
		autoscalingTarget = int(math.Round(1000.0 / function.RuntimeStats.Average))
		// for rps mode use the average runtime in milliseconds to determine how many requests a pod can process per
		// second, then round to an integer as that is what the knative config expects
	}
	for _, path := range function.PredeploymentPath {
		envCmd := cmd.NewCmd("kubectl", "apply", "-f", path)
		status := <-envCmd.Start()

		for _, line := range status.Stdout {
			fmt.Println("Predeployment command response is" + line)
		}
	}
	cmd := exec.Command(
		"bash",
		"./pkg/driver/deployment/knative.sh",
		yamlPath,
		function.Name,

		strconv.Itoa(function.CPURequestsMilli)+"m",
		strconv.Itoa(function.CPULimitsMilli)+"m",
		strconv.Itoa(function.MemoryRequestsMiB)+"Mi",
		strconv.Itoa(function.InitialScale),
		panicWindow,
		panicThreshold,

		wrapString(autoscalingMetric),
		wrapString(strconv.Itoa(autoscalingTarget)),

		wrapString(strconv.Itoa(function.ColdStartBusyLoopMs)),
	)

	stdoutStderr, err := cmd.CombinedOutput()
	log.Debug("CMD response: ", string(stdoutStderr))
	if err != nil {
		// TODO: there should be a toggle to turn off deployment because if this is fatal then we cannot test the thing locally
		log.Warnf("Failed to deploy function %s: %v\n%s\n", function.Name, err, stdoutStderr)
		return false
	}
	if endpoint := urlRegex.FindStringSubmatch(string(stdoutStderr))[1]; endpoint != function.Endpoint {
		// TODO: check when this situation happens
		log.Debugf("Update function endpoint to %s\n", endpoint)
		function.Endpoint = endpoint
	} else {
		function.Endpoint = fmt.Sprintf("%s.%s.%s", function.Name, namespace, bareMetalLbGateway)
	}
	// adding port to the endpoint
	function.Endpoint = fmt.Sprintf("%s:%d", function.Endpoint, endpointPort)
	log.Debugf("Deployed function on %s\n", function.Endpoint)

	return true
}

func wrapString(value string) string {
	return "\"" + value + "\""
}
