// Parse + compile each file (to class generation). Unknown Jenkins steps are dynamic calls, so
// only syntax and Groovy structure are checked. The @Library line is removed first.
import org.codehaus.groovy.control.*
def bad = 0
args.each { path ->
    def text = new File(path).text.replaceAll(/(?m)^@Library\(.*\) _\s*$/, '')
    try {
        def cu = new CompilationUnit(new CompilerConfiguration())
        cu.addSource(new File(path).name.replaceAll(/[^A-Za-z0-9]/, '_'), text)
        cu.compile(Phases.CLASS_GENERATION)
        println "ok    ${path}"
    } catch (e) {
        bad++
        println "FAIL  ${path}\n${e.message}"
    }
}
System.exit(bad)
