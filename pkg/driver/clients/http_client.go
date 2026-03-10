package clients

import (
	"bytes"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	log "github.com/sirupsen/logrus"
	"github.com/vhive-serverless/loader/pkg/common"
	"github.com/vhive-serverless/loader/pkg/config"
	mc "github.com/vhive-serverless/loader/pkg/metric"
)

type FunctionResponse struct {
	Status        string `json:"Status"`
	Function      string `json:"Function"`
	MachineName   string `json:"MachineName"`
	ExecutionTime int64  `json:"ExecutionTime"`
}

type httpInvoker struct {
	client      *http.Client
	loaderCfg   *config.LoaderConfiguration
	dirigentCfg *config.DirigentConfig

	isKnative   bool
	isDandelion bool
	isWorkflow  bool
}

func newHTTPInvoker(cfg *config.Configuration) *httpInvoker {
	lcfg := cfg.LoaderConfiguration
	dcfg := cfg.DirigentConfiguration

	inv := &httpInvoker{
		client:      CreateHTTPClient(lcfg.GRPCFunctionTimeoutSeconds, lcfg.InvokeProtocol, lcfg.RootCAPath),
		loaderCfg:   lcfg,
		dirigentCfg: dcfg,

		isKnative: strings.Contains(strings.ToLower(lcfg.Platform), common.PlatformKnative),
	}

	if dcfg != nil {
		inv.isDandelion = strings.Contains(strings.ToLower(dcfg.Backend), common.BackendDandelion)
		inv.isWorkflow = dcfg.Workflow
	}

	return inv
}

var payload []byte = nil
var contentType = "application/octet-stream"

func CreateRandomPayload(sizeInMB float64) *bytes.Buffer {
	if payload == nil {
		byteCount := int(sizeInMB * 1024.0 * 1024.0) // MB -> B
		payload = make([]byte, byteCount)

		n, err := rand.Read(payload)
		if err != nil || n != byteCount {
			log.Errorf("Failed to generate random %d bytes.", byteCount)
		}
	}

	return bytes.NewBuffer(payload)
}

func CreateFilePayload(filePath string) *bytes.Buffer {
	if payload == nil {
		file, err := os.Open(filePath)
		if err != nil {
			log.Fatalf("Failed to open file %s: %v", filePath, err)
		}

		buffer := &bytes.Buffer{}
		writer := multipart.NewWriter(buffer)
		part, err := writer.CreateFormFile("images", "invitro.payload")
		if err != nil {
			log.Fatalf("Failed to create form file: %v", err)
		}

		if _, err = io.Copy(part, file); err != nil {
			log.Fatalf("Failed to enter file into the form: %v", err)
		}
		if err = writer.Close(); err != nil {
			log.Fatalf("Failed to close writer: %v", err)
		}

		payload = buffer.Bytes()
		contentType = writer.FormDataContentType()
		return buffer
	}

	return bytes.NewBuffer(payload)
}

func (i *httpInvoker) functionInvocationRequest(function *common.Function, runtimeSpec *common.RuntimeSpecification) *http.Request {
	requestBody := &bytes.Buffer{}
	if i.isDandelion {
		if body := composeBusyLoopBody(function.Name, function.FunctionMetadata.Image, runtimeSpec.Runtime, function.FunctionMetadata.IterationMultiplier); body != nil {
			requestBody = body
		}
	}

	// gpu rps requests
	if i.dirigentCfg != nil && i.dirigentCfg.RpsRequestedGpu > 0 {
		ts := time.Now()
		if i.dirigentCfg.RpsFile != "" {
			requestBody = CreateFilePayload(i.dirigentCfg.RpsFile)
			log.Debugf("Took %v to create file body.", time.Since(ts))
		} else {
			requestBody = CreateRandomPayload(i.dirigentCfg.RpsDataSizeMB)
			log.Debugf("Took %v to generate request body.", time.Since(ts))
		}
	}

	protocol := "http"
	if strings.ToLower(i.loaderCfg.InvokeProtocol) == "https" {
		protocol = "https"
	}

	req, err := http.NewRequest("POST", fmt.Sprintf("%s://%s", protocol, function.Endpoint), requestBody)
	if err != nil {
		log.Errorf("Failed to create a %s request - %v\n", strings.ToUpper(protocol), err)
		return nil
	}

	// Knative derives the Host/Authority header from the sslip.io DNS resolution
	if !i.isKnative {
		req.Host = function.Name
	}

	// For JWT authorization policy
	req.Header.Set("Authorization", "Bearer "+JWTAuthorization)

	req.Header.Set("workload", function.FunctionMetadata.Image)
	req.Header.Set("function", function.Name)
	req.Header.Set("requested_cpu", strconv.FormatUint(runtimeSpec.Runtime, 10))
	req.Header.Set("requested_memory", strconv.FormatUint(runtimeSpec.Memory, 10))
	req.Header.Set("multiplier", strconv.FormatUint(function.FunctionMetadata.IterationMultiplier, 10))
	req.Header.Set("io_percentage", strconv.Itoa(function.FunctionMetadata.IOPercentage))
	if i.dirigentCfg != nil && i.dirigentCfg.RpsRequestedGpu > 0 {
		req.Header.Add("Content-Type", contentType)
	}

	if i.isDandelion {
		req.URL.Path = "/hot/matmul"
	}

	return req
}

func (i *httpInvoker) workflowInvocationRequest(wf *common.Function) *http.Request {
	if wf.WorkflowMetadata == nil {
		log.Fatal("Failed to create workflow invocation request: workflow metadata is nil")
	}

	// create request
	reqBody := bytes.NewBufferString(wf.WorkflowMetadata.InvocationRequest)
	req, err := http.NewRequest("POST", fmt.Sprintf("http://%s/workflow", wf.Endpoint), reqBody)
	if err != nil {
		log.Errorf("Failed to create a HTTP request - %v\n", err)
		return nil
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Host = wf.Name // dirigent takes request name from this

	return req
}

func (i *httpInvoker) Invoke(function *common.Function, runtimeSpec *common.RuntimeSpecification) (bool, *mc.ExecutionRecord) {
	log.Tracef("(Invoke)\t %s: %d[ms], %d[MiB]", function.Name, runtimeSpec.Runtime, runtimeSpec.Memory)

	record := &mc.ExecutionRecord{
		ExecutionRecordBase: mc.ExecutionRecordBase{
			RequestedDuration: int64(runtimeSpec.Runtime * 1e3),
			FunctionID:        function.Name,
		},
	}
	start := time.Now()
	record.StartTime = start.UnixMicro()
	record.Instance = function.Name // may get overwritten

	// create request
	var req *http.Request
	if !i.isWorkflow {
		req = i.functionInvocationRequest(function, runtimeSpec)
	} else {
		if !i.isDandelion {
			log.Fatalf("Dirigent workflows are only supported for Dandelion so far!")
		}
		req = i.workflowInvocationRequest(function)
	}
	if req == nil {
		record.ResponseTime = time.Since(start).Microseconds()
		record.ConnectionTimeout = true
		return false, record
	}

	// send request
	resp, err := i.client.Do(req)
	if err != nil {
		log.Errorf("%s - Failed to send an HTTP request to the server - %v\n", function.Name, err)

		record.ResponseTime = time.Since(start).Microseconds()
		record.ConnectionTimeout = true

		return false, record
	}

	record.GRPCConnectionEstablishTime = time.Since(start).Microseconds()

	defer HandleBodyClosing(resp)
	body, err := io.ReadAll(resp.Body)

	if err != nil || resp.StatusCode != http.StatusOK || len(body) == 0 {
		if err != nil {
			log.Errorf("HTTP request failed - %s - %v", function.Name, err)
		} else if len(body) == 0 {
			log.Errorf("HTTP request failed - %s - %s - empty response (status code: %d)", function.Name, function.Endpoint, resp.StatusCode)
		} else if resp.StatusCode != http.StatusOK {
			log.Errorf("HTTP request failed - %s - %s - non-empty response: %v - status code: %d", function.Name, function.Endpoint, string(body), resp.StatusCode)
		}

		record.ResponseTime = time.Since(start).Microseconds()
		record.FunctionTimeout = true

		return false, record
	}

	if i.isDandelion {
		err = DeserializeDandelionResponse(function, body, record, i.isWorkflow)
		if err != nil {
			log.Warnf("Failed to deserialize Dandelion response - %v - %v", string(body), err)
		}
	} else if i.dirigentCfg != nil && i.dirigentCfg.AsyncMode {
		record.AsyncResponseID = string(body)
	} else {
		err = DeserializeDirigentResponse(body, record)
		if err != nil {
			log.Warnf("Failed to deserialize Dirigent response - %v - %v", string(body), err)
		}
	}

	record.ResponseTime = time.Since(start).Microseconds()

	if strings.HasPrefix(string(body), "FAILURE - mem_alloc") {
		record.MemoryAllocationTimeout = true
	} else {
		record.ActualMemoryUsage = 0
	}

	log.Tracef("(Replied)\t %s: %s, %.2f[ms], %d[MiB]", function.Name, string(body), float64(0)/1e3, common.Kib2Mib(0))
	log.Tracef("(E2E Latency) %s: %.2f[ms]\n", function.Name, float64(record.ResponseTime)/1e3)

	return true, record
}

func DeserializeDirigentResponse(body []byte, record *mc.ExecutionRecord) error {
	var deserializedResponse FunctionResponse
	err := json.Unmarshal(body, &deserializedResponse)
	if err != nil {
		return err
	}

	record.Instance = deserializedResponse.MachineName
	record.ActualDuration = deserializedResponse.ExecutionTime

	return nil
}

func HandleBodyClosing(response *http.Response) {
	if response == nil || response.Body == nil {
		return
	}

	err := response.Body.Close()
	if err != nil {
		log.Errorf("Error closing response body - %v", err)
	}
}
