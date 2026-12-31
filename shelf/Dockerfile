FROM python:3.13-alpine
# The book opener: epub.js 0.3.93 (BSD 2-Clause, FuturePress) and the unzipper it needs, JSZip 3.10.1 (MIT).
# The build stops if either file is not exactly the one checked here. Their licences are kept beside them in /lib.
ADD --checksum=sha256:180b33059ca15e2b4f129eb7fef6cae0bf6005c02af5194d13e5cb48378d538f https://registry.npmjs.org/epubjs/-/epubjs-0.3.93.tgz /lib/epub.tgz
ADD --checksum=sha256:5117f4a2a645aeb307bf3b829c575ad58135cc97e75291e594532ab5b5b21b23 https://registry.npmjs.org/jszip/-/jszip-3.10.1.tgz /lib/jszip.tgz
RUN cd /lib && for p in epub jszip; do mkdir $p && tar xzf $p.tgz -C $p --strip-components=1 && rm $p.tgz; done \
 && mv epub/dist/epub.min.js epub.js && mv jszip/dist/jszip.min.js jszip.js \
 && mv epub/license epub.license && mv jszip/LICENSE.markdown jszip.license && rm -r epub jszip
COPY server.py mcp.py index.html reader.html news-cover.jpg /
CMD ["python", "-u", "/server.py"]
