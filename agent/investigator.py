
import json
import os
import time

from dotenv import load_dotenv
from ollama import Client

from agent.prompts import SYSTEM_PROMPT

from agent.schemas import (
    InvestigationResult,
    build_investigation_schema
)

from agent.validation import build_safe_output


class InvestigationAgent:

    def __init__(self, client=None, model=None):

        load_dotenv()

        self.model = model or os.getenv(
            "LLM_MODEL",
            "qwen2.5:3b"
        )

        self.host = os.getenv(
            "OLLAMA_HOST",
            "http://localhost:11434"
        )

        if self.host not in {
            "http://localhost:11434",
            "http://127.0.0.1:11434"
        }:

            raise ValueError(
                "Only the local Ollama host is allowed."
            )

        self.client = client or Client(
            host=self.host,
            timeout=600.0
        )

    def investigate(self, context):

        # -----------------------------------------
        # 1. Validate synthetic data
        # -----------------------------------------

        if context.get("is_synthetic") is not True:

            raise ValueError(
                "Synthetic case confirmation required."
            )

        for evidence in context["evidence"]:

            if evidence.get("is_synthetic") is not True:

                raise ValueError(
                    "Non-synthetic evidence is blocked."
                )

        start_time = time.perf_counter()

        # -----------------------------------------
        # 2. Prepare allowed evidence IDs
        # -----------------------------------------

        allowed_evidence_ids = sorted({
            "CASE-DATA",
            *[
                record["evidence_id"]
                for record in context["evidence"]
            ]
        })

        dynamic_schema = build_investigation_schema(
            context
        )

        # -----------------------------------------
        # 3. Prepare investigation input
        # -----------------------------------------

        investigation_input = {
            "case": context["case"],

            "allowed_evidence_ids":
                allowed_evidence_ids,

            "evidence":
                context["evidence"],

            "missing_evidence":
                context["missing_evidence"],

            "financial_claims":
                context["financial_claims"]
        }

        messages = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT
            },
            {
                "role": "user",
                "content": (
                    "Investigate the following case. "
                    "Return concise structured JSON.\n"
                    + json.dumps(
                        investigation_input,
                        default=str
                    )
                )
            }
        ]

        last_error = None
        diagnostics = []

        # -----------------------------------------
        # 4. Generate investigation
        # -----------------------------------------

        for attempt in range(2):

            attempt_start = time.perf_counter()

            print(
                f"\nGenerating investigation "
                f"(attempt {attempt + 1})..."
            )

            response = self.client.chat(

                model=self.model,

                messages=messages,

                format=dynamic_schema,

                options={
                    "temperature": 0,
                    "num_ctx": 8192,
                    "num_predict": 2048,
                    "repeat_penalty": 1.1
                },

                keep_alive="2m"
            )

            raw_output = (
                response.message.content or ""
            )

            # -------------------------------------
            # 5. Collect model diagnostics
            # -------------------------------------

            attempt_time = round(
                time.perf_counter() - attempt_start,
                2
            )

            diagnostic = {
                "attempt": attempt + 1,

                "stop_reason": getattr(
                    response,
                    "done_reason",
                    None
                ),

                "input_tokens": getattr(
                    response,
                    "prompt_eval_count",
                    None
                ),

                "output_tokens": getattr(
                    response,
                    "eval_count",
                    None
                ),

                "response_characters": len(
                    raw_output
                ),

                "response_time_seconds":
                    attempt_time
            }

            diagnostics.append(diagnostic)

            print("\nMODEL DIAGNOSTICS")
            print("-" * 50)

            print(
                f"Stop reason: "
                f"{diagnostic['stop_reason']}"
            )

            print(
                f"Input tokens: "
                f"{diagnostic['input_tokens']}"
            )

            print(
                f"Output tokens: "
                f"{diagnostic['output_tokens']}"
            )

            print(
                f"Response characters: "
                f"{diagnostic['response_characters']}"
            )

            print(
                f"Attempt time: "
                f"{attempt_time} seconds"
            )

            print("-" * 50)

            # -------------------------------------
            # 6. Validate generated response
            # -------------------------------------

            try:

                if diagnostic["stop_reason"] == "length":

                    raise ValueError(
                        "Model reached a generation "
                        "length limit."
                    )

                result = (
                    InvestigationResult.model_validate_json(
                        raw_output
                    )
                )

                output = build_safe_output(
                    result,
                    context
                )

                # ---------------------------------
                # 7. Prepare validated output
                # ---------------------------------

                output["model"] = self.model

                output["provider"] = "ollama"

                output["response_time_seconds"] = round(
                    time.perf_counter() - start_time,
                    2
                )

                output["attempts"] = attempt + 1

                output["model_diagnostics"] = diagnostics

                print(
                    "\nInvestigation validation successful."
                )

                return output

            # -------------------------------------
            # 8. Handle validation errors
            # -------------------------------------

            except ValueError as error:

                last_error = error

                print(
                    f"\nValidation error: {error}"
                )

                if attempt == 0:

                    correction = (
                        "The previous response failed "
                        "validation.\n"
                        "Error:\n"
                        + str(error)[:300]
                        + "\nAllowed evidence IDs:\n"
                        + json.dumps(
                            allowed_evidence_ids
                        )
                        + "\nGenerate a shorter response. "
                        "Use at most two findings, "
                        "one hypothesis and three actions. "
                        "Use only allowed evidence IDs. "
                        "Do not repeat statements. "
                        "Complete every required JSON field. "
                        "Return a complete JSON object."
                    )

                    messages = [
                        messages[0],
                        messages[1],
                        {
                            "role": "user",
                            "content": correction
                        }
                    ]

                    print(
                        "Retrying with concise instructions..."
                    )

        # -----------------------------------------
        # 9. Fail safely after two attempts
        # -----------------------------------------

        raise RuntimeError(
            f"Investigation validation failed: {last_error}"
        )
