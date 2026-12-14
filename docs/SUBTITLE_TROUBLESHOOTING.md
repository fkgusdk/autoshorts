# 자막 생성 후 영상 입히기 오류

`Generated 10 captions` 뒤 `Subtitle pipeline failed: '-cq' is not in list`가 나오면,
자막 문구 생성이 아닌 FFmpeg 명령 구성에서 실패한 것입니다.
CPU용 `libx264` 명령에는 `-cq`가 없는데 기존 코드가 `cmd.index('-cq')`를 호출하면 발생합니다.

정적 자막 폴백은 이제 `libx264 -preset veryfast -crf 23`, 단일 인코더·필터 스레드로
명령을 직접 만듭니다. NVENC 옵션을 목록에서 찾아 치환하지 않습니다.
완성 출력은 임시 경로에서 검증한 뒤 옮기며, 실패하면 이전 파일을 성공 결과로 오인하지 않습니다.

`Batch tagging ... 404`는 별도의 단어 강조·이모지 태깅 단계 오류입니다.
`OPENAI_TAGGING_MODEL`이 설정돼 있으면 우선 사용하고, 404이면 설정된 `OPENAI_MODEL`로
한 번만 다시 요청합니다. 태깅 모델이 비어 있으면 처음부터 기본 모델을 사용합니다.
같은 모델로 중복 요청하지 않으며 인증·권한·한도 오류에는 모델을 바꾸지 않습니다.
두 요청 모두 실패하면 이전처럼 태깅 없이 계속할 수 있지만, 자막 입히기 실패는 오류로 표시합니다.

설정 화면에서는 OpenAI tagging model을 현재 정상 작동하는 OpenAI model과 같게 지정하면
잘못된 모델로 첫 요청을 보내는 일도 줄일 수 있습니다. 기존 .env는 자동 변경하지 않습니다.

## 기존 CPU 수정 보존

`scripts/apply_subtitle_hotfix.py`는 가져온 커밋에서 아래 함수들만 추출해 교체합니다.

- `src/subtitle_generator.py`: `_apply_ffmpeg_subtitles`
- `src/ai_providers.py`: `_create_tagging_completion`, `_tag_with_openai`, `batch_tag_captions`

다른 함수·.env·브랜치·커밋 기록은 변경하지 않습니다. 모든 함수 교체와 Python 문법 검사를
마친 뒤 기존 파일을 홈 디렉터리에 백업하고 적용합니다.
필수 함수가 없거나 구문이 다르면 프로젝트 파일을 바꾸기 전에 중단합니다.
`python scripts/apply_subtitle_hotfix.py <commit> --check`로 적용 전 확인할 수 있습니다.

## 참고 우선 경로 확인

`Generating subtitles for ...`, `comedy_reaction style`, `shorts.py → generate_subtitles` 로그는
기존 자막 처리 경로입니다. 참고 우선 편집 경로는 `Reference-first:`로 시작합니다.
업데이트를 적용하고 Streamlit을 재시작한 뒤 참고 영상을 선택하고 **참고 스타일 분석**을
다시 실행하세요. 참고 사용을 해제하면 기존 경로를 사용합니다.

## 검증

`python -m pytest -q tests/test_subtitle_hotfix.py`

실제 FFmpeg로 음성 있는 영상·무음 영상의 H.264 출력과 자막 픽셀을 확인합니다.
404 재시도와 다른 오류 시 중단, 함수 외 기존 CPU 코드 보존은 모의 API 및 구문 비교로 확인합니다.
실제 유료 API 모델 가용성·출력 품질은 이 테스트에서 검증하지 않습니다.

외부 구현 참고: [FFmpeg libx264 옵션](https://ffmpeg.org/ffmpeg-codecs.html#libx264_002c-libx264rgb),
[OpenAI Chat Completions API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).
