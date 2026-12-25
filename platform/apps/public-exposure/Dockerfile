FROM golang:1.25-alpine AS source
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./

FROM source AS verify
RUN apk add --no-cache build-base
RUN go vet . && go test -race .

FROM source AS build
RUN CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o /public-exposure .

FROM gcr.io/distroless/static-debian12:nonroot
LABEL org.opencontainers.image.source="https://github.com/re8ch/service-backend"
COPY --from=build /public-exposure /public-exposure
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/public-exposure"]
