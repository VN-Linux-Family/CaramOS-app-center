// What Lotus, the Vietnamese keyboard of CaramOS, shows in a text box while names are typed (tools/lotus-typing.sh builds
// this with Lotus's own engine). Each line of the input is a name; the output is, separated by tabs: the name, what Telex
// and VNI show with the settings of CaramOS, and what both show when words that are not Vietnamese are left as they come
// (AutoNonVnRestore off, "w" gives "ư" everywhere), as other keyboards do.
#include "dictionary.h"
#include "input_method.h"
#include "key_processor.h"
#include "utf8.h"

#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>

using namespace lotus;

static std::string typed(const std::string& name, InputMethodId method, bool restores, const std::shared_ptr<const Dictionary>& words) {
    KeyProcessor keyboard(cachedInputMethod(method), true);
    Options      options;
    options.macroEnabled     = true;
    options.autoNonVnRestore = restores;
    options.w2u              = restores ? W2uMode::NonStart : W2uMode::Everywhere;
    options.bracketTransform = BracketTransformMode::Disabled;
    keyboard.setOptions(options);
    keyboard.setDictionary(words);
    std::u32string text;
    for (const char32_t key : utf8::decode(name)) {
        const bool taken = keyboard.processKey(static_cast<uint32_t>(key), KeyStates{});
        text += keyboard.takeCommit();
        if (!taken)
            text += key;
    }
    return utf8::encode(text + keyboard.preedit());
}

int main(int, char** argv) {
    std::ifstream     file(argv[1]);
    std::stringstream text;
    text << file.rdbuf();
    auto words = std::make_shared<Dictionary>();
    words->loadFromText(text.str());
    std::string name;
    while (std::getline(std::cin, name)) {
        std::cout << name;
        for (const bool restores : {true, false})
            for (const auto method : {InputMethodId::Telex, InputMethodId::Vni})
                std::cout << '\t' << typed(name, method, restores, words);
        std::cout << '\n';
    }
}
