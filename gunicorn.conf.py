# Gunicorn reads this file automatically when it starts.
# AI Music and AI Voice can take longer than Gunicorn's default 30-second
# limit (the AI composer call plus rendering), so allow up to 3 minutes.
timeout = 180
