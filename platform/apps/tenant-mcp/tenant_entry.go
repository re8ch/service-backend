//go:build !sessioncustody && !workloadexecutor && !catalogruntime

package main

func main() { runTenantServer() }
