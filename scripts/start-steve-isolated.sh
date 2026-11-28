#!/bin/sh
# Keep Maven output separate from the Java language server's target/ directory.
set -eu
dockerize -wait tcp://mariadb:3306 -timeout 60s
build_dir=$(mktemp -d /tmp/steve-build.XXXXXX)
cp -R /code/src /code/.mvn /code/mvnw /code/pom.xml "$build_dir/"
cd "$build_dir"
sh ./mvnw package -Pdocker,mariadb -DskipTests=true
exec java -XX:MaxRAMPercentage=85 -jar target/steve.war
