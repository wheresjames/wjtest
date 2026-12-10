# Packages at a version, run as root after the package manager's index is fresh:
#
#   sh pins.sh FAMILY NAME=VERSION...   prints each as FAMILY's package manager installs that exact
#                                       version: the newest that VERSION asks for (1.2.* : the
#                                       newest starting 1.2.); fails, saying what's there, if none
#   sh pins.sh check FAMILY NAME=VERSION...   fails unless each is installed at that version
set -eu

versions() {      # the versions of package $1 the package manager offers, one a line
  case $fam in
    apt) apt-cache madison "$1" 2>/dev/null | awk -F'|' '{gsub(/ /, "", $2); print $2}' ;;
    dnf) dnf -q list --showduplicates "$1" 2>/dev/null | awk -v n="$1" 'index($1, n ".") == 1 {print $2}' ;;
    zypper) zypper -q --non-interactive search -s --match-exact "$1" 2>/dev/null |
              awk -F'|' 'NF > 4 && $2 !~ /Name/ {gsub(/ /, "", $4); print $4}' ;;
    apk) apk policy "$1" 2>/dev/null | sed -n 's/^  \([^ ]*\):$/\1/p' ;;
    *) echo "wjtest: no versions on $fam" >&2; exit 1 ;;
  esac
}

installed() {     # the version of package $1 installed now
  case $fam in
    apt) dpkg-query -W -f '${Version}' "$1" 2>/dev/null ;;
    dnf|zypper) rpm -q --qf '%{EPOCH}:%{VERSION}-%{RELEASE}' "$1" 2>/dev/null | sed 's/^(none)://' ;;
    apk) apk info -e -v "$1" 2>/dev/null | sed "s/^$1-//" ;;
  esac
}

fits() {          # fits SPEC VERSION: the same (the epoch may be left out), or a wildcard's prefix
  bare=${2#*:}
  case $1 in
    *\*) p=${1%\*}; case $2 in "$p"*) return 0 ;; esac; case $bare in "$p"*) return 0 ;; esac ;;
    *) [ "$1" = "$2" ] || [ "$1" = "$bare" ] && return 0 ;;
  esac
  return 1
}

if [ "$1" = check ]; then
  fam=$2; shift 2
  for spec in "$@"; do
    n=${spec%%=*}; v=${spec#*=}; have=$(installed "$n")
    fits "$v" "$have" || { echo "wjtest: $n is $have, not $v" >&2; exit 1; }
  done
  exit 0
fi

fam=$1; shift
out=""
for spec in "$@"; do
  n=${spec%%=*}; v=${spec#*=}
  all=$(versions "$n" | sort -u)
  best=""
  for x in $(printf '%s\n' "$all" | sort -V); do
    if fits "$v" "$x"; then best=$x; fi
  done
  if [ -z "$best" ]; then
    echo "wjtest: no version $v of $n here (there: $(printf '%s' "$all" | tr '\n' ' ' | sed 's/ $//' || true))" >&2
    exit 1
  fi
  case $fam in
    dnf) out="$out $n-$best" ;;
    *) out="$out $n=$best" ;;
  esac
done
echo "$out"
