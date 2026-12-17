import pytest
from unittest.mock import MagicMock, patch
import sys
import os

# Ensure project root is in sys.path
sys.path.insert(0, os.getcwd())

class TestNemotronPerformance:
    """
    Verifies Nemotron (NVIDIA NIM) optimizations (RC6).
    """

    def test_call_nvidia_dynamic_timeout(self):
        """
        Verify that call_nvidia uses 150s for synthesis and 90s for others.
        """
        from core.llm import call_nvidia
        
        with patch("core.llm.OpenAI") as mock_openai:
            from unittest.mock import ANY
            # Test synthesis role (150s)
            dummy_msg = [{"role": "user", "content": "summarize this test"}]
            try:
                call_nvidia(dummy_msg, task_type="synthesis")
            except Exception: pass
            
            mock_openai.assert_called_with(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key=ANY,
                timeout=150
            )
            
            # Test planner role (90s)
            mock_openai.reset_mock()
            try:
                call_nvidia(dummy_msg, task_type="planner")
            except Exception: pass
            
            mock_openai.assert_called_with(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key=ANY,
                timeout=90
            )

    def test_route_llm_exposes_nvidia_error(self):
        """
        Verify that route_llm prints the error to stderr when NVIDIA fails.
        """
        from core.llm import route_llm
        
        with patch("core.llm.call_nvidia") as mock_call:
            mock_call.side_effect = Exception("NVIDIA Timeout Simulation")
            
            with patch("sys.stderr", new_callable=MagicMock) as mock_stderr:
                try:
                    route_llm([{"role": "user", "content": "test error logging"}], task_type="synthesis")
                except Exception: pass
                
                # Check if the error message was printed to stderr
                printed_args = [call.args[0] for call in mock_stderr.write.call_args_list]
                combined_output = "".join(printed_args)
                assert "NVIDIA FAIL" in combined_output
                assert "NVIDIA Timeout Simulation" in combined_output

    def test_deep_planner_trigger_logic(self):
        """
        Verify that _run_planner triggers deep_plan for complex tasks or context > 500 tokens.
        """
        from core.agent import _run_planner
        
        with patch("core.db.load_history") as mock_load:
            mock_load.return_value = [] # Empty history
            
            with patch("core.memory.estimate_tokens", return_value=600): # > 500 tokens
                with patch("core.planner._run_deep_planner") as mock_deep:
                    _run_planner("simple task", "actions", session_id="test_session")
                    assert mock_deep.called, "Should trigger deep planner for > 500 tokens"
            
            mock_load.reset_mock()
            with patch("core.memory.estimate_tokens", return_value=100): # < 500 tokens
                with patch("core.planner._run_deep_planner") as mock_deep:
                    # Test complexity trigger
                    _run_planner("create a complex research plan", "actions", session_id="test_session")
                    assert mock_deep.called, "Should trigger deep planner for complex task even with low tokens"

if __name__ == "__main__":
    pytest.main([__file__])
