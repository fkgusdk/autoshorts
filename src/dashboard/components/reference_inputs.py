"""Two independent browser inputs: source footage and one style reference."""
import json
import os
from pathlib import Path

import streamlit as st

from dashboard.utils.config import save_env_values
from dashboard.utils.process import build_process_env
from media_inputs import import_upload, import_youtube, owned_media_path
from style_reference import analyze_reference, reference_profile


def update_inputs(values, extras, updates):
    # A change to either input invalidates any prior combined editing plan.
    for key in ("EDIT_PLAN_JSON", "EDIT_PLAN_FOR"):
        values.pop(key, None)
        extras.pop(key, None)
    for key, value in updates.items():
        values.pop(key, None)
        if value is None:
            extras.pop(key, None)
        else:
            extras[key] = str(value)
    save_env_values(values, extras)


def render_reference_inputs(values, extras):
    st.markdown("### 🎞️ 원본 + 스타일 참고 영상")
    st.caption(
        "참고 영상의 편집 문법·자막 역할·상황과의 관계를 분석해 새 원본에 맞춰 편집합니다. 기존 자막 프리셋보다 참고 스타일이 우선합니다. 모델을 재학습하지 않습니다. "
        "링크는 YouTube 단일 영상을 지원합니다. 참고 영상은 앞 최대 60초를 사용합니다."
    )
    for col, role, label in zip(st.columns(2), ("source", "reference"), ("① 편집할 원본", "② 따라 할 스타일 참고 영상")):
        with col:
            st.markdown(f"**{label}**")
            method = st.radio("입력 방식", ["파일 업로드", "YouTube 링크"], key=f"{role}_input_method", horizontal=True)
            upload = None
            url = ""
            if method == "파일 업로드":
                upload = st.file_uploader("영상 파일", type=["mp4", "mov", "mkv", "webm", "avi", "m4v"], key=f"{role}_upload_{st.session_state.get(role + '_upload_generation', 0)}")
            else:
                url = st.text_input("YouTube 영상 주소", key=f"{role}_url", placeholder="https://www.youtube.com/watch?v=…")
            if st.button("원본 등록" if role == "source" else "참고 영상 등록", key=f"import_{role}", disabled=not (upload is not None or url.strip())):
                try:
                    with st.spinner("영상을 가져와 H.264/AAC로 준비합니다…"):
                        path = import_upload(upload, role) if upload is not None else import_youtube(url, role)
                    changes = {"EDIT_SOURCE_PATH" if role == "source" else "EDIT_REFERENCE_PATH": str(path)}
                    if role == "reference":
                        changes.update({"EDIT_REFERENCE_FOR": None, "EDIT_REFERENCE_PROFILE_JSON": None})
                    update_inputs(values, extras, changes)
                    st.session_state[role + "_upload_generation"] = st.session_state.get(role + "_upload_generation", 0) + 1
                    st.toast("영상 등록 완료")
                    st.rerun()
                except Exception as exc:
                    st.error(f"영상 등록 실패: {exc}")
            key = "EDIT_SOURCE_PATH" if role == "source" else "EDIT_REFERENCE_PATH"
            selected = extras.get(key, "")
            if selected:
                try:
                    selected_path = owned_media_path(selected, role)
                    st.caption(f"선택됨: {selected_path.name}")
                    if st.checkbox("미리보기", key=f"preview_{role}"):
                        st.video(str(selected_path))
                except ValueError as exc:
                    st.error(str(exc))
                if st.button("원본 선택 해제 · 기존 대기열 사용" if role == "source" else "참고 스타일 사용 해제", key=f"clear_{role}"):
                    # Persist empty strings so stale parent-process environment values are overridden too.
                    changes = {key: ""}
                    if role == "reference":
                        changes.update({"EDIT_REFERENCE_FOR": "", "EDIT_REFERENCE_PROFILE_JSON": ""})
                    update_inputs(values, extras, changes)
                    st.rerun()
    st.caption("원본은 최대 가로 720px·30FPS로 준비합니다. 참고 영상은 최대 가로 480px·15FPS입니다. 원본과 참고 영상은 서로 다른 폴더에 저장됩니다.")

    reference = extras.get("EDIT_REFERENCE_PATH", "").strip()
    if not reference:
        return True
    st.caption("분석 시 Gemini에는 영상·음성을, OpenAI에는 최대 36장의 참고 프레임과 가능한 경우 음성 전사를 전송합니다. 생성 시 원본도 분석하며 OpenAI는 개요 최대 48장, 클립별 최대 48장과 음성 전사 API를 사용합니다. 참고의 문장·음악을 새 영상에 복사하지 않습니다.")
    if st.button("참고 스타일 분석", key="analyze_reference_style"):
        try:
            with st.spinner("참고 영상의 편집 문법·자막 역할·상황과의 관계를 분석합니다…"):
                env = build_process_env(values, extras, os.environ)
                result = analyze_reference(Path(reference), env)
            update_inputs(values, extras, {
                "EDIT_REFERENCE_PROFILE_JSON": json.dumps(result["profile"], ensure_ascii=False),
                "EDIT_REFERENCE_FOR": result["key"],
            })
        except Exception as exc:
            st.error(f"참고 스타일 분석 실패: {exc}")
    try:
        profile = reference_profile(build_process_env(values, extras, os.environ))
        st.markdown("**참고 스타일 분석 결과**")
        st.json(profile)
        for warning in profile["unsupported"]:
            st.warning(f"재현되지 않는 요소: {warning}")
        for limitation in profile["limitations"]:
            st.caption(limitation)
    except (ValueError, OSError) as exc:
        st.info(str(exc))
        return False
    if not extras.get("EDIT_SOURCE_PATH", "").strip():
        st.info("참고 스타일로 편집할 원본도 등록해 주세요. 선택한 원본 한 개만 처리합니다.")
        return False
    try:
        owned_media_path(extras["EDIT_SOURCE_PATH"], "source")
    except ValueError as exc:
        st.error(str(exc))
        return False
    st.info("참고 스타일 → 원본 장면 선택 → 장면별 컷·줌·정지·자막 타임라인 → 렌더링 순서로 처리합니다. 기존 자막 템플릿·AI 내레이션 설정은 이 경로에 사용하지 않으며, 추가 요청이 있으면 해당 부분을 우선합니다. 완료 후 Browse에서 영상을 재생할 수 있습니다.")
    return True
