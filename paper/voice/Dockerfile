FROM python:3.13-slim
# Pocket TTS (MIT) with its English model and the voice Anna (both CC BY 4.0, Kyutai; Anna is p228 of the VCTK corpus). The package pins the files' exact versions, and they are
# fetched here, once: when it runs it has no internet. tokenizers 1.0 doesn't work with it
RUN pip install --no-cache-dir --root-user-action=ignore pocket-tts==4.0.1 tokenizers==0.22.2 torch==2.16.0 numpy==2.6.0 lameenc==1.9.0 --extra-index-url https://download.pytorch.org/whl/cpu
ENV HF_HOME=/models HF_HUB_DISABLE_TELEMETRY=1
RUN python -c "from pocket_tts import TTSModel; TTSModel.load_model().get_state_for_audio_prompt('anna')" && chmod -R a+rX /models
ENV HF_HUB_OFFLINE=1 OMP_NUM_THREADS=1
COPY server.py record.py /
USER nobody
CMD ["python", "-u", "/server.py"]
