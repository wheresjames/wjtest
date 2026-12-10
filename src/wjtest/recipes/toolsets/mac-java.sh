# Java: Eclipse Temurin's JDK into $PREFIX (its Contents/Home), and Maven into $PREFIX/maven.
. ./mac-lib.sh
fetch jdk.tar.gz
unpack jdk.tar.gz
jdk=$PREFIX
URL=$MAVEN_URL; SHA256=$MAVEN_SHA256; VERSION=$MAVEN_VERSION; PREFIX=$jdk/maven
fetch maven.tar.gz
unpack maven.tar.gz
