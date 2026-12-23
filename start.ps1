<#
双栈一键启动（Windows PowerShell 版，不用 Git Bash）。
从 老人项目/.env 读取 TOKEN_SECRET / AGENT_KEY / AGENT_URL 并设为进程环境变量，
保证 Java(8080) 与 Python(8100) 鉴权对齐；编译 Java 后按 Python→Java 顺序启动。

用法（在 Agent2 目录）：
  .\start.ps1 compile  # 只编译 Java，不跑测试、不启动
  .\start.ps1 check    # 只校验：配置 + Python 测试 + Java 编译，不启动
  .\start.ps1 python   # 只起 Python 8100
  .\start.ps1 java     # 只起 Java 8080（需 Python 已跑）
  .\start.ps1          # 起双栈；Ctrl-C 一起停
#>
param([string]$Mode = "all")

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path
$ENV_FILE = Join-Path $ROOT "老人项目\.env"
$PY_DIR   = Join-Path $ROOT "老人项目"
$JAVA_DIR = Join-Path $ROOT "backend-java"

function Read-EnvValue([string]$key) {
    if (-not (Test-Path $ENV_FILE)) { throw "缺少 $ENV_FILE" }
    $line = Get-Content $ENV_FILE | Where-Object { $_ -match "^$key=" } | Select-Object -First 1
    if (-not $line) { throw ".env 缺少 $key" }
    $value = ($line -split "=", 2)[1].Trim()
    $value = $value.Trim('"').Trim("'")
    return $value
}

function Load-Keys {
    $script:TOKEN_SECRET = Read-EnvValue "TOKEN_SECRET"
    $script:AGENT_KEY    = Read-EnvValue "AGENT_KEY"
    $script:AGENT_URL    = Read-EnvValue "AGENT_URL"
    if (-not $TOKEN_SECRET -or $TOKEN_SECRET -like "dev-only-secret*") { throw "TOKEN_SECRET 未配置真实值" }
    if (-not $AGENT_KEY -or $AGENT_KEY -like "dev-agent-key*") { throw "AGENT_KEY 未配置真实值" }
    if (-not $AGENT_URL) { throw "AGENT_URL 为空" }
    $env:TOKEN_SECRET = $TOKEN_SECRET
    $env:AGENT_KEY    = $AGENT_KEY
    $env:AGENT_URL    = $AGENT_URL
    Write-Host "✓ 已从 .env 载入 TOKEN_SECRET / AGENT_KEY / AGENT_URL（值不回显）"
}

function Build-Java {
    $M2 = Join-Path $env:USERPROFILE ".m2\repository"
    # 注意：这份 JARS 必须与 backend-java/build.sh 里的 JARS 保持一致。
    # 两处各维护一份（PS 环境可能没有 bash，不能直接调 build.sh），
    # 加依赖时两边都要改——漏一边就会出现"一条路径能编译、另一条报缺类"。
    $JARS = @(
        "org/springframework/boot/spring-boot/2.7.15/spring-boot-2.7.15.jar",
        "org/springframework/boot/spring-boot-autoconfigure/2.7.15/spring-boot-autoconfigure-2.7.15.jar",
        "org/springframework/spring-core/5.3.29/spring-core-5.3.29.jar",
        "org/springframework/spring-beans/5.3.29/spring-beans-5.3.29.jar",
        "org/springframework/spring-context/5.3.29/spring-context-5.3.29.jar",
        "org/springframework/spring-aop/5.3.29/spring-aop-5.3.29.jar",
        "org/springframework/spring-expression/5.3.29/spring-expression-5.3.29.jar",
        "org/springframework/spring-jcl/5.3.29/spring-jcl-5.3.29.jar",
        # J-01 报告落库
        "org/springframework/spring-jdbc/5.3.29/spring-jdbc-5.3.29.jar",
        "org/springframework/spring-tx/5.3.29/spring-tx-5.3.29.jar",
        "com/mysql/mysql-connector-j/8.0.33/mysql-connector-j-8.0.33.jar",
        "org/springframework/spring-web/5.3.29/spring-web-5.3.29.jar",
        "org/springframework/spring-webmvc/5.3.29/spring-webmvc-5.3.29.jar",
        "org/apache/tomcat/embed/tomcat-embed-core/9.0.79/tomcat-embed-core-9.0.79.jar",
        "org/apache/tomcat/embed/tomcat-embed-el/9.0.79/tomcat-embed-el-9.0.79.jar",
        "com/fasterxml/jackson/core/jackson-databind/2.13.5/jackson-databind-2.13.5.jar",
        "com/fasterxml/jackson/core/jackson-core/2.13.5/jackson-core-2.13.5.jar",
        "com/fasterxml/jackson/core/jackson-annotations/2.13.5/jackson-annotations-2.13.5.jar",
        "com/fasterxml/jackson/datatype/jackson-datatype-jdk8/2.13.5/jackson-datatype-jdk8-2.13.5.jar",
        "com/fasterxml/jackson/datatype/jackson-datatype-jsr310/2.13.5/jackson-datatype-jsr310-2.13.5.jar",
        "com/fasterxml/jackson/module/jackson-module-parameter-names/2.13.5/jackson-module-parameter-names-2.13.5.jar",
        "ch/qos/logback/logback-classic/1.2.12/logback-classic-1.2.12.jar",
        "ch/qos/logback/logback-core/1.2.12/logback-core-1.2.12.jar",
        "org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.jar",
        "org/slf4j/jul-to-slf4j/1.7.36/jul-to-slf4j-1.7.36.jar",
        "org/yaml/snakeyaml/1.30/snakeyaml-1.30.jar",
        "jakarta/annotation/jakarta.annotation-api/1.3.5/jakarta.annotation-api-1.3.5.jar"
    )
    $OPTIONAL = @(
        "org/apache/logging/log4j/log4j-to-slf4j/2.17.2/log4j-to-slf4j-2.17.2.jar",
        "org/apache/logging/log4j/log4j-api/2.17.2/log4j-api-2.17.2.jar"
    )
    $CP = @()
    foreach ($rel in $JARS) {
        $f = Join-Path $M2 ($rel -replace '/', '\')
        if (-not (Test-Path $f)) { throw "缺少依赖：$f" }
        $CP += $f
    }
    foreach ($rel in $OPTIONAL) {
        $f = Join-Path $M2 ($rel -replace '/', '\')
        if (Test-Path $f) { $CP += $f }
    }
    $CP += (Join-Path $M2 "org/springframework/boot/spring-boot/2.7.15/spring-boot-2.7.15.jar")

    $OUT = Join-Path $JAVA_DIR "out\classes"
    if (Test-Path $OUT) { Remove-Item -Recurse -Force $OUT }
    New-Item -ItemType Directory -Force -Path $OUT | Out-Null
    $sources = Get-ChildItem -Path (Join-Path $JAVA_DIR "src\main\java") -Recurse -Filter *.java | ForEach-Object { $_.FullName }
    Write-Host "javac 编译 $($sources.Count) 个源文件…"
    & javac --release 11 -encoding UTF-8 -cp ($CP -join ';') -d $OUT @sources
    if ($LASTEXITCODE -ne 0) { throw "javac 编译失败" }
    Copy-Item -Recurse -Force (Join-Path $JAVA_DIR "src\main\resources\*") $OUT
    Write-Host "✓ 编译完成：$OUT"
    return ,$CP
}

function Start-Python {
    Write-Host "启动 Python Agent 内核：http://127.0.0.1:8100"
    Push-Location $PY_DIR
    try { Start-Process -FilePath "python" -ArgumentList @("-m", "elder_agent.api.server", "--port", "8100") -PassThru }
    finally { Pop-Location }
}

function Start-JavaApp {
    param([string[]]$CP)
    Write-Host "启动 Java 业务服务：http://127.0.0.1:8080 （依赖 Python 8100）"
    $OUT = Join-Path $JAVA_DIR "out\classes"
    Push-Location $JAVA_DIR
    try {
        $cpAll = (@($OUT) + $CP) -join ';'
        Start-Process -FilePath "java" -ArgumentList @("-cp", $cpAll, "com.elder.ElderApplication") -PassThru
    }
    finally { Pop-Location }
}

function Run-JavaForeground {
    param([string[]]$CP)
    $OUT = Join-Path $JAVA_DIR "out\classes"
    $cpAll = (@($OUT) + $CP) -join ';'
    Write-Host "Java 业务服务（前台，Ctrl-C 停止）：http://127.0.0.1:8080"
    Push-Location $JAVA_DIR
    try { & java -cp $cpAll com.elder.ElderApplication }
    finally { Pop-Location }
}

function Run-PythonForeground {
    Write-Host "Python Agent 内核（前台，Ctrl-C 停止）：http://127.0.0.1:8100"
    Push-Location $PY_DIR
    try { & ".\.venv\Scripts\python.exe" main.py }
    finally { Pop-Location }
}

Load-Keys

switch ($Mode) {
    "compile" {
        # 与 build.sh compile 对齐：只编译，不跑测试、不启动服务
        Build-Java | Out-Null
    }
    "check" {
        Write-Host "校验模式：不启动服务"
        Push-Location $PY_DIR
        try { & python -m unittest discover -s tests -t . -q }
        finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { throw "Python 测试失败" }
        Build-Java | Out-Null
    }
    "python" {
        Run-PythonForeground
    }
    "java" {
        $cp = Build-Java
        Run-JavaForeground -CP $cp
    }
    "all" {
        $cp = Build-Java
        $pyp = Start-Python
        Start-Sleep -Seconds 2
        if ($pyp.HasExited) { throw "Python 内核启动失败，停止" }
        $jvp = Start-JavaApp -CP $cp
        Write-Host "双栈已启动：Python(pid $($pyp.Id)) + Java(pid $($jvp.Id))"
        Write-Host "老人页 http://127.0.0.1:8080/  后台 /admin  家属 /family"
        Write-Host "停止：Import-Module 方式不便，请手动 Stop-Process -Id $($pyp.Id),$($jvp.Id)"
    }
    default { throw "用法：.\start.ps1 [compile|all|python|java|check]" }
}
