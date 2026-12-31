FROM python:3.13-alpine
# Radicale (GPLv3), the hidden engine, and what it and we need. The build stops if a file is not exactly the one checked here.
ADD --checksum=sha256:876d71495ce62b0ec87a547285a95571b814d5b3f693eb1c341dfdfc3878b36d https://files.pythonhosted.org/packages/9c/43/45eafb3a58b7243f42c48025b62c48b733bef5fef0a8c9e66dd620ff15d1/radicale-3.9.4-py3-none-any.whl /wheels/
ADD --checksum=sha256:a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61 https://files.pythonhosted.org/packages/07/6c/aa3f2f849e01cb6a001cd8554a88d4c77c5c1a31c95bdf1cf9301e6d9ef4/defusedxml-0.7.1-py2.py3-none-any.whl /wheels/
ADD --checksum=sha256:6eb8d453f04020d45c0e3c8004e9a9d3ee3a95a20a4f228cd0ad4ef8f4f04084 https://files.pythonhosted.org/packages/58/ad/cf298368ab5746a49777b1e398010302fd9f360cd542ac74f4ed7e7fedcd/passlib-1.9.6-py3-none-any.whl /wheels/
ADD --checksum=sha256:63cf3d8ff8b8b59ade359006009e9de40b8bc8cc622b2187f4f08e0909b7ddde https://files.pythonhosted.org/packages/d2/61/3157f8881e8508f7254d45cc373907b369fda25e302e5a26b61da0494b9f/vobject-0.9.13-py2.py3-none-any.whl /wheels/
ADD --checksum=sha256:a5e246f79eb80475e691bf93862cead98decd8a498cf53ba0516fcdc0f50dc1c https://files.pythonhosted.org/packages/2f/a9/52b89563d154433d79b51ed1eb4842bf7334cb2696891a7fe135618853d7/python_dateutil-4.0.0-py3-none-any.whl /wheels/
ADD --checksum=sha256:7fed3fee8fd6bd4a2b7b75a8d56021d0624127bf69bd5691f115db929ac570b3 https://files.pythonhosted.org/packages/b6/25/564f3fc5b70c1398d706c51f2b1470d0ea0b1b2f96fee67877b6f5bdf3b6/pytz-2026.6-py2.py3-none-any.whl /wheels/
ADD --checksum=sha256:4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274 https://files.pythonhosted.org/packages/b7/ce/149a00dd41f10bc29e5921b496af8b574d8413afcd5e30dfa0ed46c2cc5e/six-1.17.0-py2.py3-none-any.whl /wheels/
ADD --checksum=sha256:0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec https://files.pythonhosted.org/packages/0a/66/9a06c2227fedfd4919f0eaaa8b94377d9730882a7e4f95823c9a331ab5e1/tzdata-2026.6-py2.py3-none-any.whl /wheels/
ADD --checksum=sha256:8bc797aab033668a20228951b8106f01cdc5f4ceb44f48df9f3a303c5ad4a278 https://files.pythonhosted.org/packages/22/11/0a96984f795b7050a365b5999296f736226230d9633bf9bc3dc3dc500341/icalendar-7.3.3-py3-none-any.whl /wheels/
ADD --checksum=sha256:5f6cb2d464004ba990daae725e7557f6a81c0efdc7108171ca580541c57133f1 https://files.pythonhosted.org/packages/29/4d/0ebd9bcb32e02df8d7c377c4cb406ecf4dd0627dede7b11f85714c5ea8e9/recurring_ical_events-3.10.3-py3-none-any.whl /wheels/
ADD --checksum=sha256:f3a81e02747520d2a02268be32db9757d8ee1c23433dc1b56e58f57aa1257e50 https://files.pythonhosted.org/packages/6d/52/bfda934c4f12ae82acb9863268e9536fe7033f89ff9541c50c870606c52f/x_wr_timezone-3.0.0-py3-none-any.whl /wheels/
RUN pip install --no-cache-dir --no-index --no-deps /wheels/*.whl && rm -r /wheels
COPY server.py mcp.py events.py people.py lines.py index.html /app/
CMD ["python", "-u", "/app/server.py"]
