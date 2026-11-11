# Experiment 4B methodology

Experiment 4B is a qualification-specification refinement using `gpt-5.6-terra`. It reads only the existing Experiment 4 probe comments, Experiment 4 human-comparison output, and the completed PM QC file. It makes no YouTube requests and writes only to `outputs/experiment_04b/`.

The exact classifier receives `comment_text` and `video_title`, treats the comment as primary evidence, and permits the title only to resolve shorthand. Related health experiences do not qualify without explicit or reliably understandable weight-loss/obesity context. Underweight and intentional weight-gain content are outside scope. Usefulness requires a meaningful relationship such as barrier→problem or method→outcome; bare measurements, goals, or outcomes remain personal but not useful.

The full run is blocked unless one fixed strict-structured-output call passes all 15 PM-adjudicated anchors. Its observed cost is scaled conservatively to the unique full corpus before any full-run call. The same classifier then reclassifies the 149 completed QC comments and 1,144 existing probe comments, deduplicating identical evidence across those two files while preserving both output views. The $1.50 ceiling is enforced between calls.

Differences from Experiment 4 cannot be attributed solely to Terra because Experiment 4B changes both the qualification specification and the model.
