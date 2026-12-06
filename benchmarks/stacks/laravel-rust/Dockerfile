FROM rust:1.100.1-bookworm

# The Laravel CLI (`laravel new --rust`) downloads this starter app and then runs
# `npm install`. These API tasks need no frontend, so the image fetches the same
# starter without Node.js. v0.1.2 of laravel/rust, checked by its archive hash.
ARG STARTER_COMMIT=d72b9cec3a1ee5917950983e35148fff3f471321
ARG STARTER_SHA256=4c74b6d72a5231eb63fd56d4337159f123c232a9feac7911d7e6c31f32e97066

WORKDIR /opt/laravel-rust-starter

COPY Cargo.lock /tmp/Cargo.lock

# The starter asks for laravel-rust "0.1" without a lockfile. Pin the framework
# exactly and resolve every other crate from the committed Cargo.lock.
RUN curl -fsSL --retry 3 -o /tmp/starter.tar.gz \
      "https://github.com/laravel/rust/archive/${STARTER_COMMIT}.tar.gz" \
 && echo "${STARTER_SHA256}  /tmp/starter.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/starter.tar.gz --strip-components=1 \
 && rm /tmp/starter.tar.gz \
 && sed -i 's/^laravel-rust = { version = "0.1",/laravel-rust = { version = "=0.1.2",/' Cargo.toml \
 && grep -q '^laravel-rust = { version = "=0.1.2",' Cargo.toml \
 && mv /tmp/Cargo.lock Cargo.lock

# The starter's writing-laravel-rust-apps skill reads Markdown docs from the
# laravel-rust crate, but the published 0.1.2 crate leaves them out. Install the
# docs of the same release (laravel/rust-framework v0.1.2) at a fixed path.
ARG FRAMEWORK_COMMIT=cf112683e37e1e39bbb0e5eaa1546671ab389b0c
ARG FRAMEWORK_SHA256=b9ec84b63ba55395b08e49819720ac2f97e4529ee5c9b9cfc080f340e1572e63
RUN curl -fsSL --retry 3 -o /tmp/framework.tar.gz \
      "https://github.com/laravel/rust-framework/archive/${FRAMEWORK_COMMIT}.tar.gz" \
 && echo "${FRAMEWORK_SHA256}  /tmp/framework.tar.gz" | sha256sum -c - \
 && mkdir /opt/laravel-rust-docs \
 && tar -xzf /tmp/framework.tar.gz -C /opt/laravel-rust-docs --strip-components=2 \
      "rust-framework-${FRAMEWORK_COMMIT}/docs" \
 && rm /tmp/framework.tar.gz \
 && test -f /opt/laravel-rust-docs/documentation.md

# Compile the dependencies for both profiles into the starter's shared build
# directory ($CARGO_HOME/build/laravel-rust, set in .cargo/config.toml), so a
# copy of the starter in /workspace only compiles the application crate. The
# agent runs as an unprivileged user that must write to the cache and registry.
RUN cargo build --locked \
 && cargo build --locked --release \
 && rm -rf target \
 && chmod -R a+rwX "$CARGO_HOME"

WORKDIR /workspace
