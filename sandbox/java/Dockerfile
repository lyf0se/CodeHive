FROM maven:3.9-eclipse-temurin-21

RUN useradd --create-home --shell /bin/bash runner

# Warm ~/.m2 with the same JUnit / Surefire versions used by the demo project.
# The runtime container mounts a named volume over /home/runner/.m2; Docker
# seeds that volume from this directory on first use, so offline builds work.
COPY --chown=runner:runner warmup /tmp/warmup

USER runner
RUN mvn -B -q -f /tmp/warmup/pom.xml dependency:go-offline \
    && mvn -B -q -f /tmp/warmup/pom.xml test \
    && rm -rf /tmp/warmup

WORKDIR /workspace

CMD ["mvn", "-B", "-o", "test"]
