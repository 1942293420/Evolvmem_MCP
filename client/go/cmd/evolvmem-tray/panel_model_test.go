package main

import (
	"evolvmem/agent/internal/status"
	"testing"
)

func TestFiltersKeepActualAgentIndexes(t *testing.T) {
	agents := []status.AgentMCPStatus{
		{State: "connected", Configured: true}, {State: "configured", Configured: true},
		{State: "warning", Configured: false}, {State: "connected", Configured: true}, {State: "absent"},
	}
	n := countAgents(agents)
	if n.configured != 3 || n.connected != 2 || n.pending != 3 {
		t.Fatal(n)
	}
	for f, want := range [][]int{{0, 1, 2, 3, 4}, {0, 3}, {1, 2, 4}} {
		got := visibleAgents(agents, f)
		if len(got) != len(want) {
			t.Fatal(got)
		}
		for j := range got {
			if got[j] != want[j] {
				t.Fatal(got)
			}
		}
	}
}
func TestDisconnectedOrUnconfiguredIsNotConnected(t *testing.T) {
	s := status.DashboardSnapshot{HasToken: true, HasConfig: true, Health: "healthy", DaemonRunning: true, Agents: []status.AgentMCPStatus{{State: "connected", Configured: true}, {State: "configured", Configured: true}}}
	for i := 0; i < 5; i++ {
		s.HasConfig = i != 0
		s.HasToken = i != 1
		s.Server.Checked = i != 2
		s.Server.Online = i != 3
		z := panelSnapshot(s)
		want := 0
		if i == 4 {
			want = 1
		}
		if countAgents(z.Agents).connected != want || z.Agents[1].State != "configured" || s.Agents[0].State != "connected" {
			t.Errorf("case %d %+v", i, z.Agents)
		}
	}
	if state, _ := syncState(s); state != "同步正常" {
		t.Fatal(state)
	}
	s.Paused = true
	if state, _ := syncState(s); state != "同步已暂停" {
		t.Fatal(state)
	}
	s.Paused = false
	s.PendingFailed = 12
	if _, tone := syncState(s); tone != amber {
		t.Fatal("missing retry warning")
	}
}
func TestMaskedLabels(t *testing.T) {
	if safeID("abc") == "abc" || safeID("abcdef123456789") != "abcdef…6789" {
		t.Fatal("ids")
	}
}
