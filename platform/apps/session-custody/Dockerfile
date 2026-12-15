FROM golang:1.25-alpine AS build
WORKDIR /src
COPY platform/apps/tenant-mcp/go.mod platform/apps/tenant-mcp/go.sum ./
RUN go mod download
COPY platform/apps/tenant-mcp/*.go platform/apps/tenant-mcp/*.json ./
RUN CGO_ENABLED=0 go build -tags sessioncustody -trimpath -ldflags='-s -w' -o /session-custody .

FROM scratch
LABEL org.opencontainers.image.source="https://github.com/re8ch/service-backend"
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /session-custody /session-custody
USER 65532:65532
EXPOSE 19448
ENTRYPOINT ["/session-custody"]
