package clients

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"log"
	"net"
	"net/http"
	"os"
	"time"

	"github.com/sirupsen/logrus"
	"golang.org/x/net/http2"
)

func CreateHTTPClient(timeout int, invokeProtocol string, rootCA string) *http.Client {
	client := &http.Client{
		Timeout: time.Duration(timeout) * time.Second,
	}

	switch invokeProtocol {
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
