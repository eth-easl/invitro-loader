package clients

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"log"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/sirupsen/logrus"
	"golang.org/x/net/http2"
)

func CreateHTTPClient(timeout int, invokeProtocol string, rootCA string) *http.Client {
	client := &http.Client{
		Timeout: time.Duration(timeout) * time.Second,
	}

	switch strings.ToLower(invokeProtocol) {
	case "http":
		v1 := getHttp1Transport(timeout)
		v2 := getHttp2Transport()
		client.Transport = newAutoHTTPTransport(v1, v2)
	case "http1":
		client.Transport = getHttp1Transport(timeout)
	case "http2":
		client.Transport = getHttp2Transport()
	case "https":
		client.Transport = getHttpsTransport(rootCA)
	case "grpc":
	default:
		logrus.Fatalf("Invalid invoke protocol in the configuration file.")
	}

	return client
}

type RoundTripperFunc func(*http.Request) (*http.Response, error)

// RoundTrip implements http.RoundTripper.
func (rt RoundTripperFunc) RoundTrip(r *http.Request) (*http.Response, error) {
	return rt(r)
}

func newAutoHTTPTransport(v1, v2 http.RoundTripper) http.RoundTripper {
	return RoundTripperFunc(func(r *http.Request) (*http.Response, error) {
		t := v1
		if r.ProtoMajor == 2 {
			t = v2
		}
		return t.RoundTrip(r)
	})
}

func getHttp1Transport(timeout int) *http.Transport {
	return &http.Transport{
		DialContext: (&net.Dialer{
			Timeout: time.Duration(timeout) * time.Second,
		}).DialContext,
		IdleConnTimeout:     5 * time.Second,
		MaxIdleConns:        100,
		MaxIdleConnsPerHost: 10,
		MaxConnsPerHost:     10,
	}
}

func getHttp2Transport() *http2.Transport {
	return &http2.Transport{
		AllowHTTP: true,
		DialTLSContext: func(ctx context.Context, network, addr string, cfg *tls.Config) (net.Conn, error) {
			return net.Dial(network, addr)
		},
	}
}

func getHttpsTransport(rootCAPath string) *http2.Transport {
	transport := &http2.Transport{
		TLSClientConfig: &tls.Config{
			NextProtos: []string{"h2"},
			// because of self-signed certificates
			InsecureSkipVerify: true,
		},
	}

	if rootCAPath != "" {
		cert, err := os.ReadFile(rootCAPath)
		if err != nil {
			log.Fatalf("Root CA not found - %v", err)
		}

		certPool := x509.NewCertPool()
		if ok := certPool.AppendCertsFromPEM(cert); !ok {
			log.Fatalf("Unable to append Root CA to a certificate pool")
		}

		transport.TLSClientConfig.RootCAs = certPool
	}

	return transport
}
