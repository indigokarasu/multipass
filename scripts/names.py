"""Common first names, so that "Maria can't open the file" reads as Maria's problem and not as a
stuck report of Claude's own. Taken from the most used given names in public birth statistics of
several countries; names that are also everyday words (will, mark, may, hope, grant ...) are left
out. Someone missing here can be added to people.txt in the settings folder (see settings.py)."""

FIRST_NAMES = frozenset("""
aaron abigail adam adrian aisha alan albert alejandro alex alexander alexandra alice alicia alison amanda amelia amina
amir amy ana andrea andrew andy angela anita anna anne anthony antonio arjun arthur ashley barbara beatriz ben benjamin
beth betty bill bob brandon brenda brian bruce carl carla carlos carmen carol caroline casey catherine charles charlotte
chen chloe chris christian christina christine christopher claire claudia colin craig cynthia dan daniel daniela danielle
dave david deborah debra denise dennis derek diana diane diego donald donna doris dorothy douglas edward eleanor elena
elias elizabeth ella emily emma eric erica erik ethan eva evelyn fatima felix fernando fiona francesca francisco frank
gabriel gary george gerald gloria greg gregory hannah harold harry hassan heather helen henry hugo ian ibrahim ingrid
isaac isabel isabella ivan jacob jacqueline jaime james jamie jane janet janice jason javier jean jeff jeffrey jen
jennifer jeremy jerry jesse jessica jim joan joanna joe john johnny jonathan jordan jorge jose joseph joshua joyce juan
judith judy julia julian julie justin karen karl kate katherine kathleen kathryn katie keith kelly ken kenneth kevin kim
kimberly kyle larry laura lauren lee leila leo leon leonard linda lisa liz lori louis louise lucas lucia lucy luis luke
marcus margaret maria marie marilyn mario marta martha martin mary matt matthew megan mei melissa mia michael michelle
miguel mike mohamed mohammed monica morgan nadia nancy naomi natalie nathan nicholas nicole nikhil nina noah nora olga
oliver olivia omar oscar pablo pamela pat patricia patrick paul paula pedro peter philip priya rachel rafael raj ralph
raymond rebecca ricardo richard rita robert roberto roger ronald rosa roy ruth ryan sam samantha samuel sandra sara sarah
scott sean sergio sharon shirley simon sofia sophia sophie stefan stephanie stephen steve steven stuart susan sylvia
tanya taylor teresa terry theresa thomas tim timothy tina tom tony tracy tyler valentina vanessa victor victoria vincent
virginia walter wayne wendy william yasmin yolanda yusuf zachary zoe
""".split())
