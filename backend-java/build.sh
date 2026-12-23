#!/usr/bin/env bash
# 零安装构建：不装 Maven，直接用 ~/.m2 里已缓存的 Spring Boot 2.7.15 依赖编译运行。
# 用法：./build.sh            # 编译并启动（8080）
#       ./build.sh compile    # 只编译
#
# 说明：本机 JDK 11 + 已缓存 jar 可用；若你要标准 Maven 构建，见 pom.xml（需先装 mvn）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
# javac/java 是 Windows 原生程序，不认 /c/xxx 形式，转成 C:/xxx
WINROOT=$(printf '%s' "$ROOT" | sed 's|^/\([a-zA-Z]\)/|\1:/|')
WINM2=$(printf '%s' "${M2_REPO:-$HOME/.m2/repository}" | sed 's|^/\([a-zA-Z]\)/|\1:/|')
M2="${M2_REPO:-$HOME/.m2/repository}"

JARS=(
  "org/springframework/boot/spring-boot/2.7.15/spring-boot-2.7.15.jar"
  "org/springframework/boot/spring-boot-autoconfigure/2.7.15/spring-boot-autoconfigure-2.7.15.jar"
  "org/springframework/spring-core/5.3.29/spring-core-5.3.29.jar"
  "org/springframework/spring-beans/5.3.29/spring-beans-5.3.29.jar"
  "org/springframework/spring-context/5.3.29/spring-context-5.3.29.jar"
  "org/springframework/spring-aop/5.3.29/spring-aop-5.3.29.jar"
  "org/springframework/spring-expression/5.3.29/spring-expression-5.3.29.jar"
  "org/springframework/spring-jcl/5.3.29/spring-jcl-5.3.29.jar"
  # J-01 报告落库：jdbc + 事务 + MySQL 驱动（不用 starter-jdbc，
  # 否则 Spring Boot 会自动配 DataSource，没配 url 时启动直接失败）
  "org/springframework/spring-jdbc/5.3.29/spring-jdbc-5.3.29.jar"
  "org/springframework/spring-tx/5.3.29/spring-tx-5.3.29.jar"
  "com/mysql/mysql-connector-j/8.0.33/mysql-connector-j-8.0.33.jar"
  "org/springframework/spring-web/5.3.29/spring-web-5.3.29.jar"
  "org/springframework/spring-webmvc/5.3.29/spring-webmvc-5.3.29.jar"
  "org/apache/tomcat/embed/tomcat-embed-core/9.0.79/tomcat-embed-core-9.0.79.jar"
  "org/apache/tomcat/embed/tomcat-embed-el/9.0.79/tomcat-embed-el-9.0.79.jar"
  "com/fasterxml/jackson/core/jackson-databind/2.13.5/jackson-databind-2.13.5.jar"
  "com/fasterxml/jackson/core/jackson-core/2.13.5/jackson-core-2.13.5.jar"
  "com/fasterxml/jackson/core/jackson-annotations/2.13.5/jackson-annotations-2.13.5.jar"
  "com/fasterxml/jackson/datatype/jackson-datatype-jdk8/2.13.5/jackson-datatype-jdk8-2.13.5.jar"
  "com/fasterxml/jackson/datatype/jackson-datatype-jsr310/2.13.5/jackson-datatype-jsr310-2.13.5.jar"
  "com/fasterxml/jackson/module/jackson-module-parameter-names/2.13.5/jackson-module-parameter-names-2.13.5.jar"
  "ch/qos/logback/logback-classic/1.2.12/logback-classic-1.2.12.jar"
  "ch/qos/logback/logback-core/1.2.12/logback-core-1.2.12.jar"
  "org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.jar"
  "org/slf4j/jul-to-slf4j/1.7.36/jul-to-slf4j-1.7.36.jar"
  "org/yaml/snakeyaml/1.30/snakeyaml-1.30.jar"
  "jakarta/annotation/jakarta.annotation-api/1.3.5/jakarta.annotation-api-1.3.5.jar"
)

# 可选依赖：缺了只警告（不影响 MVC 基本功能）
OPTIONAL_JARS=(
  "org/apache/logging/log4j/log4j-to-slf4j/2.17.2/log4j-to-slf4j-2.17.2.jar"
  "org/apache/logging/log4j/log4j-api/2.17.2/log4j-api-2.17.2.jar"
)

CP=""
for rel in "${JARS[@]}"; do
  f="$M2/$rel"
  if [ ! -f "$f" ]; then
    echo "✗ 缺少依赖：$f" >&2
    echo "  提示：M2_REPO=/path/to/repository ./build.sh" >&2
    exit 1
  fi
  CP="$CP$WINM2/$rel;"
done
for rel in "${OPTIONAL_JARS[@]}"; do
  f="$M2/$rel"
  if [ -f "$f" ]; then CP="$CP$WINM2/$rel;"; else echo "· 跳过可选依赖：$(basename "$f")"; fi
done

OUT="$ROOT/out"
rm -rf "$OUT/classes"
mkdir -p "$OUT/classes"
find "$ROOT/src/main/java" -name "*.java" | sed "s|^$ROOT|$WINROOT|" > "$OUT/sources.txt"
echo "javac 编译 $(wc -l < "$OUT/sources.txt" | tr -d ' ') 个源文件…"
javac --release 11 -encoding UTF-8 -cp "$CP" -d "$WINROOT/out/classes" @"$WINROOT/out/sources.txt"
cp -r "$ROOT/src/main/resources/." "$OUT/classes/"
echo "✓ 编译完成：$OUT/classes"

if [ "${1:-run}" = "compile" ]; then
  exit 0
fi
echo "启动 Java 业务服务：http://127.0.0.1:8080 （依赖 Python Agent 8100）"
exec java -cp "$WINROOT/out/classes;$CP" com.elder.ElderApplication
