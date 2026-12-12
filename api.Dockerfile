FROM python:3.12
LABEL authors="jiisanda"

WORKDIR /usr/src/app

# catdoc: text extraction from old binary Word (.doc) files, for search.
RUN apt-get update \
    && apt-get install -y --no-install-recommends catdoc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements/api.txt ./

RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r api.txt  # Fix the path here too

COPY . .

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
