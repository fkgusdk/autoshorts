"""Natural-language editing controls for the Generate page."""
import json

import streamlit as st

from edit_director import compile_prompt, plan_digest, validate_plan
from dashboard.utils.config import save_env_values
from dashboard.utils.process import build_process_env


def render_edit_prompt(values, extras):
    st.markdown("### ✍️ 나만의 편집 프롬프트")
    if extras.get("EDIT_REFERENCE_PATH", "").strip():
        st.caption("기본: 참고 영상의 편집 문법과 자막·상황의 관계를 분석하고, 새 원본에 맞춰 클립을 만듭니다. 기존 자막 프리셋보다 참고 스타일을 우선합니다.")
        def save_reference_prompt():
            extras["EDIT_PROMPT"] = st.session_state.edit_prompt_text
            for key in ("EDIT_PLAN_JSON", "EDIT_PLAN_FOR"):
                extras.pop(key, None)
                values.pop(key, None)
            save_env_values(values, extras)
        st.text_area(
            "참고 스타일에 추가할 요청 (선택)", value=extras.get("EDIT_PROMPT", ""),
            key="edit_prompt_text", height=150, max_chars=6000, on_change=save_reference_prompt,
            help="비워 두면 참고 스타일을 따릅니다. 예: 한국어 자막, 대사는 번역하고 반응 자막은 짧게. 줌은 줄여 주세요.",
        )
        st.info("Start Processing을 누르면 원본 장면을 보고 컷·줌·정지·자막 타임라인을 만듭니다. 추가 요청이 있으면 해당 부분만 참고 스타일보다 우선합니다. 기존 프롬프트 옵션으로 먼저 축소하지 않습니다.")
        return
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
        help="빈칸이면 참고 스타일 또는 기존 설정을 사용합니다. 원본 구간은 ‘01:20~01:40’처럼 명시할 수 있습니다.",
    )
    st.caption(
        "지원: 장면 선택 기준, AI 자막 문체·타이밍, 클립 길이·앞뒤 여유, 원본 구간 지정, "
        "전체 배속·고정 줌·페이드, 자막 템플릿 또는 글꼴·색·위치. "
        "정확한 글꼴·색·위치를 지정하면 애니메이션 대신 정적 자막으로 적용됩니다. "
        "줌은 자막을 포함한 전체 화면에 적용됩니다."
    )
    import os
    env = build_process_env(values, extras, os.environ)
    has_reference = bool(env.get("EDIT_REFERENCE_PATH", "").strip())
    try:
        digest = plan_digest(prompt, env)
    except (ValueError, OSError):
        digest = None
    active = bool(prompt.strip() or has_reference)
    if st.button("프롬프트 분석 · 적용 계획 보기", key="analyze_edit_prompt", disabled=not active or digest is None):
        try:
            with st.spinner("편집 요청을 분석하고 있습니다…"):
                plan = compile_prompt(prompt, build_process_env(values, extras, os.environ))
            extras["EDIT_PLAN_JSON"] = json.dumps(plan, ensure_ascii=False)
            extras["EDIT_PLAN_FOR"] = plan_digest(prompt, env)
            save_env_values(values, extras)
        except Exception as exc:
            st.error(f"프롬프트 분석 실패: {exc}")
    st.caption("추가 프롬프트 분석은 텍스트 API 1회를 사용합니다. 참고 스타일만 쓰면 추가 텍스트 API 호출 없이 적용 계획을 만듭니다. 미리 계획을 만들지 않으면 시작 시 처리합니다.")
    if active and digest is not None and extras.get("EDIT_PLAN_FOR") == digest:
        try:
            plan = validate_plan(json.loads(extras["EDIT_PLAN_JSON"]))
            st.json(plan)
            for warning in plan.get("unsupported", []):
                st.warning(f"적용되지 않는 요청: {warning}")
        except (KeyError, ValueError, TypeError):
            st.warning("저장된 편집 계획을 다시 분석해 주세요.")
    elif active:
        st.info("프롬프트가 저장됐습니다. 분석 버튼으로 실제 적용 계획과 미지원 요청을 확인하세요.")
