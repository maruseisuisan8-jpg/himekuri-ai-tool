import os
import json
import base64
from datetime import datetime, timezone, timedelta

import requests
import streamlit as st
from io import BytesIO
import hashlib
import subprocess
from openai import OpenAI, APIError, RateLimitError
from pillow_heif import register_heif_opener
from reel import make_card, render_reel

register_heif_opener()
from PIL import Image, ImageOps

# =========================================================
# 基本設定
# =========================================================
st.set_page_config(
    page_title="日めくり一言開運 AI",
    page_icon="🌿",
    layout="wide",
)

st.title("🌿 日めくり一言開運 AI")
st.caption(
    "日めくりを撮影 → AIが一言を読み取る → "
    "やさしい開運画像と投稿文を作る → Instagramへ投稿"
)

# Streamlit Community Cloud の Secrets を優先し、
# ローカル実行時は環境変数も使えるようにする
def get_secret(name, default=""):
    try:
        value = st.secrets.get(name, "")
        if value:
            return str(value)
    except Exception:
        pass
    return os.getenv(name, default)

api_key = get_secret("OPENAI_API_KEY")
text_model = get_secret("OPENAI_MODEL", "gpt-4.1-mini")
image_model = get_secret("OPENAI_IMAGE_MODEL", "gpt-image-2")

client = OpenAI(api_key=api_key) if api_key else None

def api_problem(error):
    if isinstance(error, RateLimitError):
        if error.code in ("insufficient_quota", "billing_hard_limit_reached"):
            st.warning("OpenAI APIの利用枠に達しました。手入力・文字カード・自分の声の録音で続けられます。")
        else:
            st.warning("OpenAI APIの利用制限です。少し時間をおいて再試行するか、手入力・文字カード・録音で続けてください。")
    else:
        st.error(f"OpenAIの処理を完了できませんでした（{getattr(error, 'status_code', None) or '通信エラー'}）。")


def reset_media():
    for key in ("generated_image_bytes", "generated_image_name", "ig_creation_id",
                "wp_image_url", "video", "video_key", "prepared_key"):
        st.session_state.pop(key, None)
    st.session_state.generated_image_bytes = None
    st.session_state.ig_creation_id = None


def reset_draft():
    reset_media()
    for key in ("result", "confirmed_calendar_date", "instagram_caption_editor",
                "voice_script", "recorded", "manual_word", "manual_date"):
        st.session_state.pop(key, None)
    st.session_state.result = None


# 日本標準時（JST）で日付を統一する
def japan_today():
    return datetime.now(timezone(timedelta(hours=9))).date().isoformat()

# =========================================================
# セッション
# =========================================================
defaults = {
    "result": None,
    "generated_image_bytes": None,
    "generated_image_name": None,
    "ig_creation_id": None,
    "wp_image_url": None,
}
for key, value in defaults.items():
    if key not in st.session_state:
        st.session_state[key] = value

# =========================================================
# 入力
# =========================================================
uploaded = st.file_uploader(
    "今日の日めくり写真を選択してください",
    type=["jpg", "jpeg", "png", "webp", "heic", "heif"],
    on_change=reset_draft,
)

hashtags = st.text_input(
    "ハッシュタグ",
    value="#今日の運勢 #開運 #日めくり #日めくり一言開運",
)

st.info(
    "元の日めくり写真は読み取り専用です。"
    "投稿には開運画像か、一言を載せた文字カードを使います。"
)

if uploaded:
    try:
        original_image = ImageOps.exif_transpose(Image.open(uploaded))
        original_image.thumbnail((1800, 1800))
    except (OSError, ValueError, Image.DecompressionBombError):
        st.error("この写真を開けませんでした。別の写真を選んでください。")
        st.stop()
    with st.expander("読み取りができないときは手入力"):
        manual_date = st.text_input("写真の日付", key="manual_date")
        manual_word = st.text_area("写真に書かれた一言", key="manual_word", max_chars=300)
        if st.button("この一言で続ける", disabled=not (manual_date.strip() and manual_word.strip())):
            reset_media()
            for key in ("confirmed_calendar_date", "instagram_caption_editor", "voice_script", "recorded"):
                st.session_state.pop(key, None)
            st.session_state.result = dict(calendar_date=manual_date, one_word=manual_word,
                instagram_caption=f"{manual_date}　{manual_word}\n\n{hashtags}")
    st.image(
        original_image,
        caption="読み取り用の日めくり写真（この写真は投稿しません）",
        width=360,
    )

# =========================================================
# 1. 日めくりを読み取り、投稿文を作成
# =========================================================
if uploaded and st.button("① 今日の一言を読み取る", type="primary"):
    if not client:
        st.error("OPENAI_API_KEY が設定されていません。")
        st.stop()

    buffer = BytesIO()
    original_image.convert("RGB").save(buffer, "JPEG", quality=85)
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")
    mime = "image/jpeg"

    prompt = f"""
あなたは「日めくり一言開運」の編集者です。
添付の日めくり画像を正確に読み取ってください。
読めない箇所は絶対に推測せず「確認できません」としてください。

今日の日付は {japan_today()} です。

必ず次のJSONだけを返してください。
{{
  "calendar_date": "画像から確認できた日付",
  "one_word": "画像の中心となる今日の一言・格言を原文どおり",
  "original_fortune": "画像に書かれた運勢や説明の原文",
  "easy_explanation": "今日の一言を、やさしく前向きに100〜180字で説明",
  "today_action": [
    "今日できる小さな行動1",
    "今日できる小さな行動2",
    "今日気をつけたいこと"
  ],
  "instagram_caption": "Instagram用。最初に日付と今日の一言。やさしく親しみやすい文章を200〜400字。最後に {hashtags}",
  "narration": "今日の一言の意味に沿って、お母さんが子ども一人に話しかける自然な日本語で短い2〜3文。日付・タグ・絵文字は読まない",
  "image_mood": "今日の一言に合う自然風景のイメージを日本語で短く"
}}

重要:
- 元画像の内容を勝手に変えない。
- 占い・格言にない具体的な事実を作らない。
- 人を不安にさせる断定表現は避ける。
"""

    try:
        with st.spinner("日めくりを読み取っています..."):
            response = client.responses.create(
                model=text_model,
                input=[{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {
                            "type": "input_image",
                            "image_url": f"data:{mime};base64,{b64}",
                        },
                    ],
                }],
            )

    except APIError as error:
        api_problem(error)
        st.stop()

    raw = response.output_text.strip()

    # ```json ... ``` が返った場合にも対応
    if raw.startswith("```"):
        raw = raw.replace("```json", "", 1).replace("```", "").strip()

    try:
        result = json.loads(raw)
        if not isinstance(result, dict) or not isinstance(result.get("one_word"), str):
            raise ValueError()
        reset_media()
        for key in ("confirmed_calendar_date", "instagram_caption_editor", "voice_script", "recorded"):
            st.session_state.pop(key, None)
        st.session_state.result = result
        st.success("今日の一言を読み取りました。")
    except ValueError:
        st.error("AIの返答を整理できませんでした。もう一度実行してください。")
        st.text_area("AIの返答", raw, height=300)
        st.stop()

data = st.session_state.result

# =========================================================
# 2. 内容確認・AI画像生成
# =========================================================
if data:
    st.divider()
    st.subheader("☀️ 今日の一言")

    # 投稿前に日付を目視確認・修正できるようにする
    confirmed_date = st.text_input(
        "投稿する日付（画像の日付を確認し、必要なら修正してください）",
        value=data.get("calendar_date") or "",
        key="confirmed_calendar_date",
    )
    previous_date = data.get("calendar_date", "")
    if previous_date != confirmed_date:
        reset_media()
        if previous_date:
            caption = st.session_state.get("instagram_caption_editor", data.get("instagram_caption", ""))
            st.session_state.instagram_caption_editor = caption.replace(previous_date, confirmed_date, 1)
        data["calendar_date"] = confirmed_date

    c1, c2 = st.columns(2)
    with c1:
        st.write("**日付:**", data.get("calendar_date", ""))
        st.write("**今日の一言:**", data.get("one_word", ""))
        st.write("**元の内容:**", data.get("original_fortune", ""))

    with c2:
        st.write("**やさしく言うと:**")
        st.write(data.get("easy_explanation", ""))
        st.write("**今日のポイント:**")
        for item in data.get("today_action", []):
            st.write("・", item)

    st.subheader("📸 Instagram投稿文")
    instagram_caption = st.text_area(
        "投稿文",
        value=data.get("instagram_caption", ""),
        height=230,
        key="instagram_caption_editor",
    )

    if st.button("一言を文字カードにする（AI画像を使わず作成）", disabled=not confirmed_date.strip()):
        reset_media()
        st.session_state.generated_image_bytes = make_card(confirmed_date, data["one_word"][:300])
        st.session_state.generated_image_name = "himekuri_card.png"

    if st.button("② やさしい開運画像を作る", type="primary"):
        if not client:
            st.error("OPENAI_API_KEY が設定されていません。")
            st.stop()

        one_word = data.get("one_word", "")
        calendar_date = data.get("calendar_date", "")
        explanation = data.get("easy_explanation", "")
        image_mood = data.get("image_mood", "")

        image_prompt = f"""
Instagramの「日めくり一言開運」用の正方形ポスターを1枚作ってください。

【固定する世界観】
- やさしい、穏やか、温かい、上品
- 日本の自然を感じる美しい風景
- 朝日、夕日、穏やかな海、空、山、草花、木漏れ日などを、
  今日の言葉に合うように自然に選ぶ
- パステル調の光、柔らかな空気感
- 威圧的・力強すぎる・暗すぎる表現は禁止
- 人物は基本的に入れない
- 写真のように美しいが、少し絵画的で癒やされる雰囲気
- Instagramで見た瞬間に心が落ち着くデザイン
- 余白を十分に取り、文字を読みやすくする

【文字の雰囲気】
- 日本語は、細めで優しい手書き風・筆文字風
- 太く荒々しい書、いかつい書体、極端な黒太字は禁止
- 色は焦げ茶、淡い茶、生成りなど自然な色
- 装飾は小さな葉や細い曲線程度で上品に

【必ず表示する内容】
上部に小さく「今日の一言」
日付: {calendar_date}
中央に一番大きく「{one_word}」
その下に、読みやすい小さめの文字で:
「{explanation}」
下部に小さく「日めくり一言開運」
最後に「今日も、よい一日を」

【今日の風景イメージ】
{image_mood}

重要:
- 日本語をできるだけ正確に表示する。
- 文字が風景に埋もれないようにする。
- 文字量が多すぎる場合は説明文を自然に短くしてよいが、
  「{one_word}」は絶対に変えない。
- ロゴ、透かし、SNSのUIは入れない。
"""

        try:
            with st.spinner("今日の一言に合う、やさしい画像を作っています..."):
                image_result = client.images.generate(
                    model=image_model,
                    prompt=image_prompt,
                    size="1024x1024",
                    quality="medium",
                    output_format="png",
                    n=1,
                )

            image_b64 = image_result.data[0].b64_json
            if not image_b64:
                st.error("画像データを取得できませんでした。")
                st.stop()

            image_bytes = base64.b64decode(image_b64)
            st.session_state.generated_image_bytes = image_bytes
            st.session_state.generated_image_name = (
                f"himekuri_kaiun_{japan_today()}.png"
            )
            st.session_state.ig_creation_id = None
            st.session_state.wp_image_url = None
            st.success("新しい開運画像ができました。")

        except APIError as error:
            api_problem(error)

# =========================================================
# 3. 生成画像の確認
# =========================================================
if st.session_state.generated_image_bytes:
    st.divider()
    st.subheader("🌿 Instagramに載せる画像")
    st.image(
        st.session_state.generated_image_bytes,
        caption="投稿に使う画像",
        width=600,
    )

    st.download_button(
        "画像を保存する",
        data=st.session_state.generated_image_bytes,
        file_name=st.session_state.generated_image_name or "himekuri_kaiun.png",
        mime="image/png",
    )

    kind = st.radio("投稿の形式", ["音声付きリール", "画像のみ"])
    is_reel = kind == "音声付きリール"
    media_bytes = st.session_state.generated_image_bytes
    if is_reel:
        source = st.radio("読み上げる声", ["やさしいAI音声", "自分の声を録音"])
        script = st.text_area("読み上げる言葉", key="voice_script", max_chars=1200,
            value=data.get("narration") or f"ねえ、今日の言葉は「{data['one_word']}」だよ。")
        recording = None
        if source == "自分の声を録音":
            recording = st.audio_input("ここを押して録音", key="recorded")
        voice_key = (hashlib.sha256(media_bytes).digest(), source, script,
                     hashlib.sha256(recording.getvalue()).digest() if recording else None)
        if st.button("音声付きリールを作る", disabled=not (
            script.strip() and (client if source == "やさしいAI音声" else recording))):
            try:
                with st.spinner("音声と縦型動画を作っています…"):
                    sound = recording.getvalue() if recording else client.audio.speech.create(
                        model=get_secret("OPENAI_TTS_MODEL", "gpt-4o-mini-tts"), voice="coral",
                        input=script, instructions="日本語で、お母さんがそばにいる子どもに優しく語りかけるように。落ち着いた温かい声で、文の間に少し間を置いてください。").content
                    st.session_state.video = render_reel(media_bytes, sound)
                    st.session_state.video_key = voice_key
            except APIError as error:
                api_problem(error)
            except (OSError, subprocess.SubprocessError):
                st.error("動画に変換できませんでした。録音を短くしてもう一度お試しください。")
        if st.session_state.get("video_key") != voice_key:
            st.stop()
        media_bytes = st.session_state.video
        st.video(media_bytes)
        st.download_button("リール動画を保存", media_bytes, "himekuri_reel.mp4", "video/mp4")
        if source == "やさしいAI音声":
            instagram_caption = instagram_caption.rstrip() + "\n\n音声はAIによる読み上げです。"
            st.caption("投稿文の末尾に「音声はAIによる読み上げです。」が入ります。")
    else:
        jpeg = BytesIO()
        Image.open(BytesIO(media_bytes)).convert("RGB").save(jpeg, "JPEG", quality=92)
        media_bytes = jpeg.getvalue()
    draft_key = (kind, hashlib.sha256(media_bytes).hexdigest(), instagram_caption)
    if st.session_state.get("prepared_key") != draft_key:
        st.session_state.ig_creation_id = None

    # =====================================================
    # 4. WordPressへAI画像をアップロード → IGコンテナ作成
    # =====================================================
    st.divider()
    st.subheader("📤 Instagram投稿")

    st.info(
        "まず投稿準備をします。この時点ではまだInstagramには公開されません。"
    )

    if len(instagram_caption) > 2200:
        st.warning("投稿文を2,200文字以内にしてください。")
    if st.button("③ Instagram投稿の準備をする", disabled=not instagram_caption.strip() or len(instagram_caption) > 2200):
        ig_token = get_secret("INSTAGRAM_ACCESS_TOKEN")
        ig_user_id = get_secret("INSTAGRAM_USER_ID")
        wp_url = get_secret("WORDPRESS_URL")
        wp_username = get_secret("WORDPRESS_USERNAME")
        wp_password = get_secret("WORDPRESS_APP_PASSWORD")

        if not ig_token or not ig_user_id:
            st.error("Instagramの接続情報が不足しています。")
            st.stop()

        if not wp_url or not wp_username or not wp_password:
            st.error("WordPressの接続情報が不足しています。")
            st.stop()

        try:
            with st.spinner("AI画像を公開用に準備しています..."):
                filename = "himekuri_reel.mp4" if is_reel else "himekuri_post.jpg"
                wp_response = requests.post(
                    f"{wp_url.rstrip('/')}/wp-json/wp/v2/media",
                    auth=(wp_username, wp_password),
                    headers={
                        "Content-Disposition": f'attachment; filename="{filename}"',
                        "Content-Type": "video/mp4" if is_reel else "image/jpeg",
                    },
                    data=media_bytes,
                    timeout=60,
                )

            if wp_response.status_code != 201:
                st.error("WordPressへの画像準備に失敗しました。")
                st.write("エラー番号:", wp_response.status_code)
                try:
                    st.write(wp_response.json())
                except Exception:
                    st.write(wp_response.text[:500])
                st.stop()

            media = wp_response.json()
            image_url = media.get("source_url", "")

            if not image_url:
                st.error("公開画像URLを取得できませんでした。")
                st.stop()

            st.session_state.wp_image_url = image_url

            with st.spinner("Instagram投稿を準備しています..."):
                container_response = requests.post(
                    f"https://graph.instagram.com/{ig_user_id}/media",
                    data={
                        **({"media_type": "REELS", "video_url": image_url} if is_reel else {"image_url": image_url}),
                        "caption": instagram_caption,
                        "access_token": ig_token,
                    },
                    timeout=60,
                )

            container_data = container_response.json()

            if container_response.ok and container_data.get("id"):
                st.session_state.prepared_key = draft_key
                st.session_state.ig_creation_id = container_data["id"]
                st.success("Instagram投稿の準備ができました。")
                st.warning("まだ公開されていません。下で最終確認してください。")
            else:
                st.error("Instagram投稿の準備に失敗しました。")
                st.write(
                    container_data.get("error", {}).get(
                        "message", "詳細不明"
                    )
                )

        except Exception as e:
            st.error("投稿準備中にエラーが発生しました。")
            st.caption("通信状態と接続設定を確認してください。")

# =========================================================
# 5. Instagramへ実際に公開
# =========================================================
if st.session_state.ig_creation_id:
    st.divider()
    st.success("投稿準備済みです。")

    try:
        status_response = requests.get(f"https://graph.instagram.com/{st.session_state.ig_creation_id}",
            params={"fields": "status_code", "access_token": get_secret("INSTAGRAM_ACCESS_TOKEN")}, timeout=20)
        status = status_response.json().get("status_code")
    except (ValueError, requests.RequestException):
        status = None
    if status != "FINISHED":
        if status in ("EXPIRED", "ERROR"):
            st.error("Instagramで処理できませんでした。投稿の準備をやり直してください。")
        elif status == "PUBLISHED":
            st.success("この投稿は公開済みです。")
        else:
            st.info("公開準備の完了を待っています。少し待ってから確認してください。")
        st.button("準備状況を確認")
        st.stop()

    confirm = st.checkbox(
        "内容を確認しました。Instagramへ投稿します。", key=f"confirm_{st.session_state.ig_creation_id}"
    )

    if st.button(
        "④ Instagramへ公開する",
        type="primary",
        disabled=not confirm,
    ):
        ig_token = get_secret("INSTAGRAM_ACCESS_TOKEN")
        ig_user_id = get_secret("INSTAGRAM_USER_ID")
        creation_id = st.session_state.ig_creation_id

        try:
            with st.spinner("Instagramへ投稿しています..."):
                publish_response = requests.post(
                    f"https://graph.instagram.com/{ig_user_id}/media_publish",
                    data={
                        "creation_id": creation_id,
                        "access_token": ig_token,
                    },
                    timeout=60,
                )

            publish_data = publish_response.json()

            if publish_response.ok and publish_data.get("id"):
                st.success("Instagramへの投稿が完了しました！")
                st.write("投稿ID:", publish_data.get("id"))
                st.session_state.ig_creation_id = None
                st.session_state.wp_image_url = None
            else:
                st.error("Instagramへの投稿に失敗しました。")
                st.write(
                    publish_data.get("error", {}).get(
                        "message", "詳細不明"
                    )
                )

        except Exception as e:
            st.error("Instagram投稿中にエラーが発生しました。")
            st.caption("通信状態と接続設定を確認してください。")

# =========================================================
# 接続確認
# =========================================================
st.divider()
with st.expander("🔗 Instagram接続を確認する"):
    if st.button("Instagramの接続を確認"):
        ig_token = get_secret("INSTAGRAM_ACCESS_TOKEN")
        ig_user_id = get_secret("INSTAGRAM_USER_ID")

        if not ig_token or not ig_user_id:
            st.error("Instagramの接続情報が設定されていません。")
        else:
            try:
                response = requests.get(
                    "https://graph.instagram.com/me",
                    params={
                        "fields": "id,username",
                        "access_token": ig_token,
                    },
                    timeout=20,
                )
                ig_data = response.json()

                if response.ok and ig_data.get("id"):
                    st.success("Instagramに接続できました。")
                    st.write(
                        "Instagramユーザー名:",
                        ig_data.get("username", "確認できませんでした"),
                    )
                    st.write(
                        "ユーザーID一致:",
                        str(ig_data.get("id")) == str(ig_user_id),
                    )
                else:
                    st.error("Instagramへの接続を確認できませんでした。")
                    st.write(
                        ig_data.get("error", {}).get(
                            "message", "詳細不明"
                        )
                    )
            except Exception as e:
                st.error("接続確認中にエラーが発生しました。")
                st.caption("通信状態と接続設定を確認してください。")

st.divider()
st.markdown(
    """
### 毎日の使い方
1. iPhoneで日めくりを撮影
2. このアプリで写真を選ぶ
3. 「今日の一言を読み取る」
4. 開運画像または文字カードを作る
5. 音声付きリールを選び、動画を作って試聴
6. Instagram投稿の準備
7. 最後にInstagramへ公開

**元の日めくり写真はInstagramには投稿されません。**
"""
)
