package generator

func ComputeBusyLoopPeriod(memory uint64) int {
	// data for AWS from STeLLAR - IISWC'21
	if memory <= 10 {
		return 300
	} else if memory <= 60 {
		return 750
	} else {
		return 1250
	}
}
