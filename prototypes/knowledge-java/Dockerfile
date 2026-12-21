FROM maven:3.10.3-eclipse-temurin-25-alpine AS build

WORKDIR /src

COPY pom.xml ./
RUN mvn -B -q dependency:go-offline

COPY src ./src
RUN mvn -B -q package

# A runtime with only the JDK modules that jdeps finds in the service and its libraries, minus
# java.desktop, which only amqp-client's JSON tools and pgjdbc's PGpoint use. jlink leaves out
# the class-data sharing archive a full JDK ships with, so it is generated again here.
RUN jlink \
        --add-modules java.base,java.management,java.naming,java.security.jgss,java.security.sasl,java.sql,jdk.httpserver,jdk.jfr,jdk.unsupported \
        --strip-debug --no-header-files --no-man-pages \
        --compress=zip-6 \
        --generate-cds-archive \
        --output /runtime

FROM alpine:3.24

COPY --from=build /runtime /opt/java
COPY --from=build /src/target/lib /app/lib
COPY --from=build /src/target/knowledge.jar /app/knowledge.jar

EXPOSE 8012

# Sized for a 256 MB container: a 64 MB heap leaves room for metaspace, code cache and threads.
ENTRYPOINT ["/opt/java/bin/java", "-XX:+UseSerialGC", "-Xmx64m", "-XX:+ExitOnOutOfMemoryError", \
            "-jar", "/app/knowledge.jar"]
