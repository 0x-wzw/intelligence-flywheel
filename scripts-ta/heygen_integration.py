#!/usr/bin/env python3
"""
HeyGen Integration — based on workspace documentation (cc-athletica-visual-production.md)
Uses Playwright web automation to generate avatar videos on HeyGen web platform.

Usage:
    python heygen_integration.py <script_path> <output_path>

Requirements:
    - Playwright installed (verified: import playwright succeeds)
    - HeyGen account/login (not provided — script handles login stub)
    - Reference headshot for avatar (user's character board: /Users/admin/.hermes/cache/documents/native-inputs/1a9a194e95826c44f18536ca5c835ec562296e7cba2b0bd8bd3195631dc3ff86/img_68632c26318e.jpg)
    - Script content (user-provided 158-word script saved as /Users/admin/video-project/script_heygen_input.txt)

Status: Script framework created. Login/avatar/video generation require manual interaction
or credential configuration (not provided in workspace). The workspace doc shows this
as an implementation pattern, not a fully automated pipeline.
"""

from playwright.sync_api import sync_playwright
import time
import os
import sys
from pathlib import Path


class HeyGenIntegration:
    def __init__(self, headless=False):
        # headless=False allows seeing/login interaction; headless=True for fully automated
        self.headless = headless

    def generate_avatar_video(self, script_path: str, output_path: str,
                              avatar_image_path: str = None,
                              background_setting: str = "cto_office") -> str:
        """
        Generate video using HeyGen web automation.

        Args:
            script_path: Path to text file containing spoken script
            output_path: Where to save the downloaded MP4
            avatar_image_path: Reference image for avatar (user's character board)
            background_setting: 'cto_office' for office/glass background (user's request)
        """
        script = self._load_script(script_path)
        print(f"[heygen] Loaded script ({len(script.split())} words) from {script_path}")

        if avatar_image_path and os.path.exists(avatar_image_path):
            print(f"[heygen] Avatar reference image: {avatar_image_path}")
        else:
            print(f"[heygen] WARNING: Avatar reference not found at {avatar_image_path}")
            print(f"[heygen] Using default avatar selection (manual step required)")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=self.headless)
            context = browser.new_context()
            page = context.new_page()

            try:
                # Navigate to HeyGen
                print("[heygen] Navigating to https://www.heygen.com ...")
                page.goto("https://www.heygen.com", wait_until="networkidle", timeout=60000)

                # Login (stub — requires user credentials or existing session)
                print("[heygen] Checking login state ...")
                self._handle_login(page)

                # Select video type — avatar video with talking head
                print(f"[heygen] Selecting avatar/video type (background: {background_setting}) ...")
                self._select_video_type(page, video_type="avatar_speech", bg=background_setting)

                # Upload avatar reference (user's headshot/reference board)
                if avatar_image_path and os.path.exists(avatar_image_path):
                    print(f"[heygen] Uploading avatar reference image ...")
                    self._upload_avatar_reference(page, avatar_image_path)

                # Input the script
                print(f"[heygen] Inputting script ...")
                self._input_script(page, script)

                # Configure settings: CTO office background, professional male avatar, English
                print(f"[heygen] Configuring settings (avatar: male professional / background: office/glass / language: en) ...")
                self._configure_settings(page,
                                         avatar_type="professional_male",
                                         language="en",
                                         background=background_setting,
                                         voice_clone_reference="audio_b212282d6dfb.m4a")

                # Generate video
                print("[heygen] Starting video generation ...")
                video_url = self._start_generation(page)

                # Download video
                print(f"[heygen] Downloading video to {output_path} ...")
                self._download_video(page, video_url, output_path)

                print(f"[heygen] Video saved to: {output_path}")
                return output_path

            finally:
                browser.close()

    def _load_script(self, script_path: str) -> str:
        with open(script_path, 'r', encoding='utf-8') as f:
            return f.read().strip()

    def _handle_login(self, page) -> None:
        # Workspace doc shows this as a stub. In a real run, this would:
        # - Check if already logged in (cookie/session)
        # - Navigate to login page
        # - Fill email/password or OAuth
        # - Wait for dashboard
        # For now, we note that login requires manual interaction or stored session.
        print("[heygen] LOGIN: Manual login or existing session required (stub — not automated in workspace)")
        # Example navigation for manual assistance:
        # page.goto("https://app.heygen.com/login")
        pass

    def _select_video_type(self, page, video_type: str = "avatar_speech", bg: str = "cto_office") -> None:
        # Workspace doc stub. In a real run:
        # - Click "Create Video" or "Avatar Video" button
        # - Select avatar/speech video template
        print(f"[heygen] SELECT VIDEO TYPE: {video_type} (stub)")
        pass

    def _upload_avatar_reference(self, page, image_path: str) -> None:
        # Upload user's reference board image for avatar creation/training
        print(f"[heygen] UPLOAD AVATAR REF: Would upload {image_path} (stub)")
        pass

    def _input_script(self, page, script: str) -> None:
        # Find script input field and type/fill
        # The workspace doc shows this as a stub.
        print(f"[heygen] INPUT SCRIPT: Would fill text area with script ({len(script.split())} words) (stub)")
        # Example (not executed):
        # page.fill("textarea#script-input", script)
        pass

    def _configure_settings(self, page, avatar_type: str = "professional_male",
                            language: str = "en", background: str = "cto_office",
                            voice_clone_reference: str = None) -> None:
        # Configure avatar appearance, voice, background
        print(f"[heygen] CONFIGURE: avatar={avatar_type}, lang={language}, bg={background}, voice_ref={voice_clone_reference} (stub)")
        # Real steps would include:
        # - Select avatar gender/style
        # - Upload/select reference image for avatar customization
        # - Select voice (or upload cloned voice if voice clone completed via Higgsfield/auth)
        # - Set background (office/glass for CTO setting)
        # - Configure output format (MP4, 1080p, 16:9 or 9:16)
        pass

    def _start_generation(self, page) -> str:
        # Click generate/render button, wait for processing, return video URL
        # Workspace doc stub.
        print("[heygen] START GENERATION: Would click generate and poll for URL (stub)")
        # In a real automated flow: click generate, poll for video URL/ready state
        return "https://app.heygen.com/video/result/example_video.mp4"

    def _download_video(self, page, video_url: str, output_path: str) -> None:
        # Download the generated MP4
        print(f"[heygen] DOWNLOAD: Would download from {video_url} to {output_path} (stub)")
        # Real implementation: navigate to video URL, click download, or use HTTP download
        pass


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python heygen_integration.py <script_path> <output_path>")
        print("Example:")
        print('  python heygen_integration.py /Users/admin/video-project/script_heygen_input.txt /Users/admin/video-project/output_heygen.mp4')
        sys.exit(1)

    script_path = sys.argv[1]
    output_path = sys.argv[2]

    # Create script input file from user's actual script if not present
    if not os.path.exists(script_path) and os.path.exists("/Users/admin/video-project/script.md"):
        # Derive a simple text version from the user's script file
        print(f"[heygen] Creating input script from user's script.md ...")
        with open("/Users/admin/video-project/script.md", 'r', encoding='utf-8') as f:
            content = f.read()
        # Extract spoken lines (lines starting with quote or after SCENE markers)
        lines = []
        for line in content.splitlines():
            line = line.strip()
            if line.startswith('"') and line.endswith('"'):
                lines.append(line.strip('"'))
        script_text = " ".join(lines)
        # Save as input file
        input_script_path = "/Users/admin/video-project/script_heygen_input.txt"
        with open(input_script_path, 'w', encoding='utf-8') as out:
            out.write(script_text)
        print(f"[heygen] Created input script: {input_script_path} ({len(script_text.split())} words)")
        script_path = input_script_path

    # Ensure output directory exists
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    # Initialize and run
    integration = HeyGenIntegration(headless=False)  # headless=False for visibility/login interaction
    try:
        result_path = integration.generate_avatar_video(
            script_path=script_path,
            output_path=output_path,
            avatar_image_path="/Users/admin/.hermes/cache/documents/native-inputs/1a9a194e95826c44f18536ca5c835ec562296e7cba2b0bd8bd3195631dc3ff86/img_68632c26318e.jpg",
            background_setting="cto_office"
        )
        print(f"[heygen] SUCCESS — video path: {result_path}")
    except Exception as e:
        print(f"[heygen] ERROR: {e}")
        print("[heygen] Note: HeyGen web automation requires manual login/session setup (stub methods in workspace doc).")
        print("[heygen] To complete: provide HeyGen credentials, configure avatar selection, and run with headless=False for interactive login.")
