# Google Flow manual acceptance

Use your existing Google Flow access. Studio opens the public Flow site and prepares local files and prompts. It does not sign in, call unofficial APIs or publish content.

1. Create a project and choose one or more permitted photos from the configured local folder or official Pexels/Unsplash discovery. Each selected photo receives an independent production record; selecting it is sufficient, with no photo approval step.
2. Select one photo in **Projects** and choose **Prepare Motion Prompt**. Nature Studio analyzes the photo, saves the original and 9:16 Flow image, and records a permanent, checksum-bound handoff for that photo.
3. Use **Copy Prompt** and **Copy Negative Prompt**, then choose **Open Google Flow**. Upload the linked source image yourself and request the stationary-camera 10–15 second clip with subtle natural movement.
4. Download the result. Choose **Import Video** for the matching photo, or save it as the job ID shown in the handoff's expected download path. Nature Studio checks duration, vertical format, frame rate, integrity and duplicates before accepting it.
5. Nature Studio normalizes accepted video with FFmpeg, creates a preview and runs the existing OpenCV camera, composition, lighting, flicker and motion checks. A passing project video waits for the later sound stages; final video approval is not available until Agent 4 completes sound editing. Publishing remains manual.

This workflow requires your own Flow session and access. No real Flow generation is performed by the automated fixture tests.
