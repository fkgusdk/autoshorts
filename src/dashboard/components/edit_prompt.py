"""Natural-language editing controls for the Generate page."""
import json

import streamlit as st

from edit_director import compile_prompt, prompt_digest, validate_plan
from dashboard.utils.config import save_env_values
from dashboard.utils.process import build_process_env


def render_edit_prompt(values, extras):
    st.markdown("### ✍️ 나만의 편집 프롬프트")
    st.caption(
        "예: 클러치 장면 위주로 20초씩. 자막은 한국어로 짧게, 노란색 하단. "
        "1.2배속, 전체 화면 1.1배 줌, 끝에 0.3초 페이드아웃."
    )

    def save_prompt():
        extras["EDIT_PROMPT"] = st.session_state.edit_prompt_text
        extras.pop("EDIT_PLAN_JSON", None)
        extras.pop("EDIT_PLAN_FOR", None)
        # load_env_values also includes extras in values; remove stale copies there too.
        values.pop("EDIT_PLAN_JSON", None)
        values.pop("EDIT_PLAN_FOR", None)
        save_env_values(values, extras)

    prompt = st.text_area(
        "자막·효과·클립 타이밍 요청",
        value=extras.get("EDIT_PROMPT", ""),
        key="edit_prompt_text", height=150, max_chars=6000,
        on_change=save_prompt,
        help="빈칸이면 기존 설정을 사용합니다. 원본 구간은 ‘01:20~01:40’처럼 명시할 수 있습니다.",
    )
    st.caption(
        "지원: 장면 선택 기준, AI 자막 문체·타이밍, 클립 길이·앞뒤 여유, 원본 구간 지정, "
        "전체 배속·고정 줌·페이드, 자막 템플릿 또는 글꼴·색·위치. "
        "정확한 글꼴·색·위치를 지정하면 애니메이션 대신 정적 자막으로 적용됩니다. "
        "줌은 자막을 포함한 전체 화면에 적용됩니다."
    )
    if st.button("프롬프트 분석 · 적용 계획 보기", key="analyze_edit_prompt", disabled=not prompt.strip()):
        import os
        try:
            with st.spinner("편집 요청을 분석하고 있습니다…"):
                plan = compile_prompt(prompt, build_process_env(values, extras, os.environ))
            extras["EDIT_PLAN_JSON"] = json.dumps(plan, ensure_ascii=False)
            extras["EDIT_PLAN_FOR"] = prompt_digest(prompt)
            save_env_values(values, extras)
        except Exception as exc:
            st.error(f"프롬프트 분석 실패: {exc}")
    st.caption("분석에는 설정된 AI 제공자의 텍스트 API 호출 1회가 사용됩니다. 미리 분석하지 않으면 작업 시작 시 분석합니다.")
    if prompt.strip() and extras.get("EDIT_PLAN_FOR") == prompt_digest(prompt):
        try:
            plan = validate_plan(json.loads(extras["EDIT_PLAN_JSON"]))
            st.json(plan)
            for warning in plan.get("unsupported", []):
                st.warning(f"적용되지 않는 요청: {warning}")
        except (KeyError, ValueError, TypeError):
            st.warning("저장된 편집 계획을 다시 분석해 주세요.")
    elif prompt.strip():
        st.info("프롬프트가 저장됐습니다. 분석 버튼으로 실제 적용 계획과 미지원 요청을 확인하세요.")
