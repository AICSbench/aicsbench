FROM php:8.5.12-cli-bookworm

RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      git curl ca-certificates libonig-dev libpq-dev \
 && docker-php-ext-install -j"$(nproc)" mbstring pdo_pgsql pgsql \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
